"""Publish today's plan to Home Assistant as sensors (SPEC §9).

REST-created states are not persistent (gone after an HA restart), so they are
pushed on startup, shortly after every change (debounced), at 00:01 local time
and every 10 minutes. Errors are logged and retried on the next tick.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from datetime import date, timedelta
from typing import Any, Optional

from ..clock import Clock, resolve_timezone, seconds_until
from ..db import Database
from ..normalize import fold
from ..repositories import persons as persons_repo
from ..repositories import recipes as recipes_repo
from ..repositories import slots as slots_repo
from ..schemas import SLOT_TYPES, Person, Recipe
from ..services import nutrition
from ..services.shopping import format_quantity, round_quantity
from .client import HAClient, HAError

logger = logging.getLogger(__name__)

PREFIX = "sensor.meal_planner_"
NOTHING_PLANNED = "Nic naplánováno"
NO_PREP = "Žádná"
MAX_STATE_LEN = 255
MAX_ATTR_BYTES = 4000  # HA's recorder warns above 16 KB; the spec asks for < 4 KB
MAX_INGREDIENTS = 20
PERIOD_S = 600
DEBOUNCE_S = 5.0

SLOT_NAMES = {
    "breakfast": "snídaně",
    "snack_am": "dopolední svačina",
    "lunch": "oběd",
    "snack_pm": "odpolední svačina",
    "dinner": "večeře",
}
SLOT_ICONS = {
    "breakfast": "mdi:coffee",
    "snack_am": "mdi:food-apple",
    "lunch": "mdi:silverware-fork-knife",
    "snack_pm": "mdi:food-apple",
    "dinner": "mdi:silverware-variant",
}


def truncate(text: str, limit: int = MAX_STATE_LEN) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def person_slugs(persons: list[Person]) -> dict[int, str]:
    result: dict[int, str] = {}
    for p in persons:
        slug = re.sub(r"[^a-z0-9]+", "_", fold(p.name)).strip("_") or f"osoba_{p.id}"
        if slug in result.values():
            slug = f"{slug}_{p.id}"
        result[p.id] = slug
    return result


def _attr_size(attributes: dict[str, Any]) -> int:
    return len(json.dumps(attributes, ensure_ascii=False).encode("utf-8"))


def _ingredient_lines(recipe: Recipe, persons: list[Person]) -> list[str]:
    factor = sum(p.portion_factor for p in persons) / recipe.servings
    return [
        f"{i.name} {format_quantity(round_quantity(i.quantity * factor, i.unit), i.unit)}"
        for i in recipe.ingredients[:MAX_INGREDIENTS]
    ]


def _fit(attributes: dict[str, Any]) -> dict[str, Any]:
    """Drop ingredient lines until the attributes fit the size budget."""
    while _attr_size(attributes) > MAX_ATTR_BYTES and attributes.get("ingredients"):
        attributes["ingredients"] = attributes["ingredients"][:-1]
    return attributes


def build_states(
    conn: sqlite3.Connection, today: date, ingress_url: str
) -> dict[str, tuple[str, dict[str, Any]]]:
    """entity_id -> (state, attributes) for all sensors."""
    persons = persons_repo.list_persons(conn)
    tomorrow = today + timedelta(days=1)
    slots = {(s.date, s.slot_type): s for s in slots_repo.list_range(conn, today, tomorrow) if s.recipe_id}
    recipes = recipes_repo.get_many(conn, (s.recipe_id for s in slots.values()))
    states: dict[str, tuple[str, dict[str, Any]]] = {}

    # Today's meals
    day_proteins = []
    for slot_type in SLOT_TYPES:
        slot = slots.get((today, slot_type))
        recipe = recipes.get(slot.recipe_id) if slot else None
        attributes: dict[str, Any] = {
            "friendly_name": f"Jídelníček: {SLOT_NAMES[slot_type]}",
            "icon": SLOT_ICONS[slot_type],
            "date": today.isoformat(),
            "ingress_url": ingress_url,
        }
        if recipe is None:
            state = NOTHING_PLANNED
            day_proteins.append(None)
            attributes.update(protein_by_person={}, prep_mins=0, cook_mins=0, is_leftover=False, ingredients=[])
        else:
            state = truncate(recipe.title)
            day_proteins.append(recipe.protein_per_serving_g)
            attributes.update(
                protein_by_person={
                    p.name: round(nutrition.protein_for_person(recipe.protein_per_serving_g, p), 1)
                    for p in persons
                },
                prep_mins=recipe.prep_time_mins,
                cook_mins=recipe.cook_time_mins,
                is_leftover=slot.is_leftover,
                ingredients=_ingredient_lines(recipe, persons),
            )
        states[f"{PREFIX}today_{slot_type}"] = (state, _fit(attributes))

    # What to prepare today for tomorrow (thawing, soaking, marinating)
    items = []
    for slot_type in SLOT_TYPES:
        slot = slots.get((tomorrow, slot_type))
        if slot is None or slot.is_leftover:
            continue
        recipe = recipes.get(slot.recipe_id)
        for prep in recipe.advance_prep if recipe else []:
            items.append({"action": prep.action, "recipe": recipe.title, "slot": SLOT_NAMES[slot_type]})
    prep_state = truncate(" / ".join(i["action"] for i in items)) if items else NO_PREP
    prep_attrs = {
        "friendly_name": "Jídelníček: příprava na zítřek",
        "icon": "mdi:clipboard-text-clock",
        "date": tomorrow.isoformat(),
        "items": items,
        "ingress_url": ingress_url,
    }
    while _attr_size(prep_attrs) > MAX_ATTR_BYTES and prep_attrs["items"]:
        prep_attrs["items"] = prep_attrs["items"][:-1]
    states[f"{PREFIX}tomorrow_prep"] = (prep_state, prep_attrs)

    # Protein per person today (leftovers are eaten too)
    slugs = person_slugs(persons)
    for summary in nutrition.day_summary(persons, day_proteins):
        person = summary.person
        states[f"{PREFIX}protein_{slugs[person.id]}"] = (
            str(round(summary.planned_g)),
            {
                "friendly_name": f"Bílkoviny dnes: {person.name}",
                "icon": "mdi:food-steak",
                "unit_of_measurement": "g",
                "state_class": "measurement",
                "target_g": summary.target_g,
                "percent": summary.percent,
                "status": summary.status,
            },
        )
    return states


class HASync:
    def __init__(self, db: Database, client: HAClient, clock: Clock, debounce_s: float = DEBOUNCE_S) -> None:
        self.db = db
        self.client = client
        self.clock = clock
        self.debounce_s = debounce_s
        self.ingress_url: Optional[str] = None
        self._tz_loaded = False
        self._pending: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self.last_error: Optional[str] = None
        self._synced_once = False

    async def _load_ha_info(self) -> None:
        """Time zone and ingress slug, read once (retried until they succeed)."""
        if not self._tz_loaded:
            config = await self.client.get_config()
            tz = resolve_timezone(config.get("time_zone"))
            if tz is not None:
                self.clock.tz = tz
            self._tz_loaded = True
        if self.ingress_url is None:
            info = await self.client.get_addon_info()
            slug = info.get("slug")
            if slug:
                self.ingress_url = f"/hassio/ingress/{slug}"

    async def sync_now(self) -> bool:
        """Push all sensors. Never raises; returns False on failure."""
        async with self._lock:
            try:
                await self._load_ha_info()
                with self.db.connection() as conn:
                    states = build_states(conn, self.clock.today(), self.ingress_url or "")
                for entity_id, (state, attributes) in states.items():
                    await self.client.set_state(entity_id, state, attributes)
            except HAError as exc:
                self.last_error = str(exc)
                logger.warning("Home Assistant sync failed: %s", exc)
                return False
            except Exception:
                self.last_error = "unexpected error"
                logger.exception("Home Assistant sync failed")
                return False
            first_after_error = self.last_error is not None or not self._synced_once
            self.last_error = None
            self._synced_once = True
            log = logger.info if first_after_error else logger.debug
            log("Synced %d sensors to Home Assistant", len(states))
            return True

    def request_sync(self) -> None:
        """Sync a few seconds after the last change (many quick edits -> one push)."""
        if self._pending is not None and not self._pending.done():
            self._pending.cancel()
        self._pending = asyncio.get_running_loop().create_task(self._delayed())

    async def _delayed(self) -> None:
        await asyncio.sleep(self.debounce_s)
        await self.sync_now()

    async def run_forever(self) -> None:
        """Startup sync, then every 10 minutes and right after 00:01 local time."""
        await self.sync_now()
        while True:
            wait = min(PERIOD_S, seconds_until(self.clock.now(), 0, 1) + 1)
            await asyncio.sleep(wait)
            await self.sync_now()

    def cancel(self) -> None:
        if self._pending is not None:
            self._pending.cancel()
