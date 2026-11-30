"""Per-person protein math (SPEC §7.1). Pure functions, no DB access.

All values are estimates ("odhad"): they come from recipe-level numbers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Literal, Mapping, Optional, Sequence

from ..schemas import Person

ProteinStatus = Literal["ok", "warn", "low"]

OK_RATIO = 0.95
WARN_RATIO = 0.80


def total_portion_factor(persons: Sequence[Person]) -> float:
    return sum(p.portion_factor for p in persons)


def slot_reference_target(
    persons: Sequence[Person], slot_protein_share: Mapping[str, float], slot_type: str
) -> float:
    """Protein per 1.0 serving that a recipe in this slot should reach:
    (sum of daily targets / sum of portion factors) x share of the slot."""
    factors = total_portion_factor(persons)
    if factors <= 0:
        return 0.0
    targets = sum(p.daily_protein_target_g for p in persons)
    return targets / factors * slot_protein_share[slot_type]


def protein_for_person(protein_per_serving_g: float, person: Person) -> float:
    return protein_per_serving_g * person.portion_factor


def daily_protein_by_person(
    persons: Sequence[Person], slot_proteins: Iterable[Optional[float]]
) -> dict[int, float]:
    """Planned protein per person id for one day.

    `slot_proteins` holds protein_per_serving_g for each slot of the day
    (None for an empty slot). Leftover slots count: they are eaten too.
    """
    per_serving = sum(p for p in slot_proteins if p)
    return {person.id: per_serving * person.portion_factor for person in persons}


def percent_of_target(planned_g: float, target_g: float) -> int:
    if target_g <= 0:
        return 0
    return round(planned_g / target_g * 100)


def protein_status(planned_g: float, target_g: float) -> ProteinStatus:
    """green >= 95 %, amber 80-95 %, red < 80 %."""
    if target_g <= 0:
        return "ok"
    ratio = planned_g / target_g
    if ratio >= OK_RATIO:
        return "ok"
    if ratio >= WARN_RATIO:
        return "warn"
    return "low"


@dataclass(frozen=True)
class PersonDay:
    person: Person
    planned_g: float
    target_g: int
    percent: int
    status: ProteinStatus


def day_summary(persons: Sequence[Person], slot_proteins: Iterable[Optional[float]]) -> list[PersonDay]:
    totals = daily_protein_by_person(persons, list(slot_proteins))
    result = []
    for person in persons:
        planned = totals[person.id]
        target = person.daily_protein_target_g
        result.append(
            PersonDay(
                person=person,
                planned_g=planned,
                target_g=target,
                percent=percent_of_target(planned, target),
                status=protein_status(planned, target),
            )
        )
    return result
