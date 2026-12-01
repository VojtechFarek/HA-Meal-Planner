"""Filling slots with AI, planning a whole week, and the weekly auto-plan scheduler.

The planner route (step by step, with progress) and the scheduler (all at once,
in the background) share `fill_slot_with_ai` and the generator.
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from ..clock import Clock
from ..db import Database
from ..ha.client import HAClient, HAError
from ..llm import LLMClient, LLMError
from ..repositories import recipes as recipes_repo
from ..repositories import settings as settings_repo
from ..repositories import slots as slots_repo
from ..schemas import HouseholdSettings
from . import batch, planner

logger = logging.getLogger(__name__)

LAST_RUN_KEY = "_auto_plan_last"
CATCH_UP_HOURS = 12  # run a missed plan if the add-on comes back within this time
CHECK_INTERVAL_S = 600  # re-read settings at least this often


async def fill_slot_with_ai(
    db: Database, llm: Optional[LLMClient], day: date, slot_type: str, hint: str = ""
) -> str:
    """Ask the AI for a recipe, store it as a draft and put it in the slot. Raises LLMError."""
    if llm is None:
        raise LLMError("AI je vypnutá (chybí API klíč).")
    with db.connection() as conn:
        state = planner.PlanState.load(conn, planner.week_start_of(day))
        req = planner.build_ai_request(state, day, slot_type, hint=hint, avoid_titles=recipes_repo.titles(conn))
    draft = await llm.generate_recipe(req)  # no DB connection held while waiting
    with db.connection() as conn:
        recipe_id = recipes_repo.create(conn, draft, status="draft", source="ai")
        batch.set_recipe(conn, day, slot_type, recipe_id)
    return draft.title


@dataclass
class PlanOutcome:
    week_start: date
    placed: int = 0
    leftovers: int = 0
    ai_filled: int = 0
    unfilled: list[str] = field(default_factory=list)  # "Út 2. 6. oběd: reason"


async def plan_week(
    db: Database, llm: Optional[LLMClient], week_start: date, rng: Optional[random.Random] = None
) -> PlanOutcome:
    """Fill the empty slots of a week: cookbook first, then AI one slot at a time."""
    from ..web import slot_name  # Czech labels; imported lazily (web imports templates)

    outcome = PlanOutcome(week_start=week_start)
    with db.connection() as conn:
        state = planner.PlanState.load(conn, week_start, rng=rng or random.Random())
        result = planner.generate(state, week_start, ai_enabled=llm is not None)
        planner.persist_placements(conn, result.placed)
    outcome.placed = len(result.placed)
    outcome.leftovers = result.leftovers
    outcome.unfilled = [f"{slot_name(d, st)}: {reason}" for d, st, reason in result.unfilled]
    for day, slot_type in result.ai_queue:
        with db.connection() as conn:
            if slots_repo.get(conn, day, slot_type) is not None:
                continue
        try:
            await fill_slot_with_ai(db, llm, day, slot_type)
            outcome.ai_filled += 1
        except LLMError as exc:
            outcome.unfilled.append(f"{slot_name(day, slot_type)}: {exc}")
    return outcome


def plural(n: int, one: str, few: str, many: str) -> str:
    """Czech plural: 1 jídlo, 2-4 jídla, 0/5+ jídel."""
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


def notification_text(outcome: PlanOutcome) -> str:
    planned = outcome.placed + outcome.ai_filled
    parts = [f"Příští týden je naplánovaný: {planned} {plural(planned, 'jídlo', 'jídla', 'jídel')}"]
    extras = []
    if outcome.leftovers:
        extras.append(f"{outcome.leftovers}× zbytky")
    if outcome.ai_filled:
        n = outcome.ai_filled
        extras.append(f"{n} {plural(n, 'nový recept', 'nové recepty', 'nových receptů')} od AI")
    if extras:
        parts[0] += f" ({', '.join(extras)})"
    parts[0] += "."
    if outcome.unfilled:
        n = len(outcome.unfilled)
        parts.append(
            f"{n} {plural(n, 'jídlo zbývá', 'jídla zbývají', 'jídel zbývá')} doplnit ručně."
        )
    parts.append("Nákupní seznam je připravený.")
    return " ".join(parts)


async def send_notification(
    client: Optional[HAClient], service: str, title: str, message: str, url: str = ""
) -> None:
    """Call e.g. notify.mobile_app_phone. Raises HAError (or ValueError if not configured)."""
    if not service:
        raise ValueError("Není nastavená služba pro upozornění.")
    if client is None:
        raise HAError("Home Assistant není dostupný.")
    domain, _, name = service.partition(".")
    data: dict = {"title": title, "message": message}
    if url:  # HA companion app: open the add-on when the notification is tapped
        data["data"] = {"url": url, "clickAction": url}
    await client.call_service(domain, name, data)


# --- Scheduler -------------------------------------------------------------------------------

def last_due(now: datetime, weekday: int, hour: int) -> datetime:
    """The most recent scheduled time at or before `now` (same time zone as now)."""
    due = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    due -= timedelta(days=(now.weekday() - weekday) % 7)
    if due > now:
        due -= timedelta(days=7)
    return due


class AutoPlanner:
    def __init__(
        self,
        db: Database,
        llm_getter: Callable[[], Optional[LLMClient]],
        ha_client: Optional[HAClient],
        clock: Clock,
        url_getter: Callable[[], str] = lambda: "",
    ) -> None:
        self.db = db
        self.llm_getter = llm_getter
        self.ha_client = ha_client
        self.clock = clock
        self.url_getter = url_getter

    def _settings(self) -> tuple[HouseholdSettings, Optional[datetime]]:
        with self.db.connection() as conn:
            household = settings_repo.load(conn)
            raw = settings_repo.get_internal(conn, LAST_RUN_KEY)
        last = None
        if raw:
            try:
                last = datetime.fromisoformat(raw)
            except ValueError:
                last = None
        return household, last

    def _remember(self, when: datetime) -> None:
        with self.db.connection() as conn:
            settings_repo.set_internal(conn, LAST_RUN_KEY, when.isoformat(timespec="seconds"))

    async def tick(self, now: Optional[datetime] = None) -> Optional[PlanOutcome]:
        """Run the weekly plan if it is due. Returns the outcome when it ran."""
        now = now or self.clock.now()
        household, last = self._settings()
        if not household.auto_plan_enabled:
            return None
        due = last_due(now, household.auto_plan_weekday, household.auto_plan_hour)
        if last is None:
            # Just switched on: start counting from now instead of planning immediately.
            self._remember(now)
            return None
        if last.tzinfo is None and due.tzinfo is not None:
            last = last.replace(tzinfo=due.tzinfo)
        if last >= due:
            return None
        self._remember(now)  # before running: a crash mid-run must not loop
        if now - due > timedelta(hours=CATCH_UP_HOURS):
            logger.info("Auto-plan for %s missed (add-on was off), skipping", due.date())
            return None
        week_start = planner.week_start_of(now.date()) + timedelta(days=7)
        logger.info("Auto-planning the week of %s", week_start)
        outcome = await plan_week(self.db, self.llm_getter(), week_start)
        if household.notify_service:
            try:
                await send_notification(
                    self.ha_client, household.notify_service, "Jídelníček",
                    notification_text(outcome), self.url_getter(),
                )
            except (HAError, ValueError) as exc:
                logger.warning("Auto-plan notification failed: %s", exc)
        return outcome

    async def run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # never let the scheduler die
                logger.exception("Auto-plan failed")
            await asyncio.sleep(self._seconds_to_next_check())

    def _seconds_to_next_check(self) -> float:
        household, _last = self._settings()
        if not household.auto_plan_enabled:
            return CHECK_INTERVAL_S
        now = self.clock.now()
        next_due = last_due(now, household.auto_plan_weekday, household.auto_plan_hour) + timedelta(days=7)
        return max(1.0, min(CHECK_INTERVAL_S, (next_due - now).total_seconds() + 1))
