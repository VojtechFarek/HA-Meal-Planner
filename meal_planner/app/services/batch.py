"""Batch cooking: leftover link rules, shopping scale and slot changes that
must keep links consistent (SPEC §7.5)."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Optional, Sequence

from ..repositories import recipes as recipes_repo
from ..repositories import slots as slots_repo
from ..repositories.slots import Slot
from ..schemas import SLOT_TYPES, Person, Recipe

LEFTOVER_SLOT_TYPES = ("lunch", "dinner")


def slot_order(day: date, slot_type: str) -> tuple[date, int]:
    return (day, SLOT_TYPES.index(slot_type))


def can_be_source(recipe: Optional[Recipe]) -> bool:
    return recipe is not None and "main" in recipe.meal_types and recipe.batch_friendly


def leftover_violations(
    source: Slot,
    source_recipe: Optional[Recipe],
    target_day: date,
    target_slot_type: str,
    leftover_max_days: int,
    allowed_slot_types: tuple[str, ...] = LEFTOVER_SLOT_TYPES,
) -> list[str]:
    """Why `target` can't be a leftover of `source`; empty when the link is allowed.
    `allowed_slot_types`: slots taking main dishes (only lunch with light dinners)."""
    problems = []
    if source.is_leftover:
        problems.append("Zdrojem nemůžou být zbytky.")
    if not can_be_source(source_recipe):
        problems.append("Recept není vhodný na vaření do zásoby.")
    if target_slot_type not in allowed_slot_types:
        if allowed_slot_types == ("lunch",):
            problems.append("Při lehkých večeřích lze zbytky naplánovat jen na oběd.")
        else:
            problems.append("Zbytky lze naplánovat jen na oběd nebo večeři.")
    if slot_order(target_day, target_slot_type) <= slot_order(source.date, source.slot_type):
        problems.append("Zbytky musí být až po uvaření.")
    elif (target_day - source.date).days > leftover_max_days:
        problems.append(f"Zbytky nejpozději {leftover_max_days} dny po uvaření.")
    return problems


def shopping_scale(n_leftovers: int, persons: Sequence[Person]) -> float:
    """Portions to buy for a source slot: (1 + leftovers) x sum of portion factors.
    Leftover slots themselves contribute nothing."""
    return (1 + n_leftovers) * sum(p.portion_factor for p in persons)


# --- Slot changes (DB) ---------------------------------------------------------------

def eligible_sources(
    conn: sqlite3.Connection,
    target_day: date,
    target_slot_type: str,
    leftover_max_days: int,
    allowed_slot_types: tuple[str, ...] = LEFTOVER_SLOT_TYPES,
) -> list[tuple[Slot, Recipe]]:
    """Earlier cooked slots the target could take leftovers from, newest first."""
    candidates = slots_repo.list_range(conn, target_day - timedelta(days=leftover_max_days), target_day)
    recipes = recipes_repo.get_many(conn, (s.recipe_id for s in candidates))
    result = []
    for slot in candidates:
        recipe = recipes.get(slot.recipe_id)
        if recipe and not leftover_violations(
            slot, recipe, target_day, target_slot_type, leftover_max_days, allowed_slot_types
        ):
            result.append((slot, recipe))
    result.sort(key=lambda pair: slot_order(pair[0].date, pair[0].slot_type), reverse=True)
    return result


def clear_slot(conn: sqlite3.Connection, slot: Slot) -> list[Slot]:
    """Empty a slot. A source takes its leftover slots with it. Returns the cleared leftovers."""
    leftovers = slots_repo.leftovers_of(conn, slot.id)
    for leftover in leftovers:
        slots_repo.delete(conn, leftover.id)
    slots_repo.delete(conn, slot.id)
    return leftovers


def set_recipe(conn: sqlite3.Connection, day: date, slot_type: str, recipe_id: int) -> int:
    """Put a recipe in a slot. Replacing a source clears its leftovers;
    replacing a leftover just unlinks it."""
    existing = slots_repo.get(conn, day, slot_type)
    if existing is not None:
        for leftover in slots_repo.leftovers_of(conn, existing.id):
            slots_repo.delete(conn, leftover.id)
    return slots_repo.upsert(conn, day, slot_type, recipe_id, None)


def link_leftover(
    conn: sqlite3.Connection,
    source_slot_id: int,
    target_day: date,
    target_slot_type: str,
    leftover_max_days: int,
    allowed_slot_types: tuple[str, ...] = LEFTOVER_SLOT_TYPES,
) -> int:
    """Make the target slot eat leftovers of the source. Raises ValueError (Czech message)."""
    source = slots_repo.get_by_id(conn, source_slot_id)
    if source is None:
        raise ValueError("Zdrojové jídlo už neexistuje.")
    recipe = recipes_repo.get(conn, source.recipe_id) if source.recipe_id else None
    problems = leftover_violations(
        source, recipe, target_day, target_slot_type, leftover_max_days, allowed_slot_types
    )
    if problems:
        raise ValueError(" ".join(problems))
    existing = slots_repo.get(conn, target_day, target_slot_type)
    if existing is not None:
        for leftover in slots_repo.leftovers_of(conn, existing.id):
            slots_repo.delete(conn, leftover.id)
    return slots_repo.upsert(conn, target_day, target_slot_type, source.recipe_id, source.id)


def leftovers_for_confirm(conn: sqlite3.Connection, day: date, slot_type: str) -> list[Slot]:
    """Leftover slots that would be cleared by replacing or clearing this slot."""
    existing = slots_repo.get(conn, day, slot_type)
    return slots_repo.leftovers_of(conn, existing.id) if existing else []
