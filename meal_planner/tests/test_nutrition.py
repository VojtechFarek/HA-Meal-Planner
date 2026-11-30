from __future__ import annotations

import pytest

from app.normalize import ingredient_key, normalize_name
from app.schemas import HouseholdSettings, Person
from app.services import nutrition

PERSONS = [
    Person(id=1, name="Osoba 1", daily_protein_target_g=160, portion_factor=1.2),
    Person(id=2, name="Osoba 2", daily_protein_target_g=110, portion_factor=0.8),
]
SHARES = HouseholdSettings().effective_slot_protein_share


@pytest.mark.parametrize(
    "slot_type, expected",
    [("breakfast", 33.75), ("snack_am", 13.5), ("lunch", 33.75), ("snack_pm", 13.5), ("dinner", 40.5)],
)
def test_slot_reference_target(slot_type, expected):
    # (160 + 110) / (1.2 + 0.8) = 135 g per 1.0 serving per day
    assert nutrition.slot_reference_target(PERSONS, SHARES, slot_type) == pytest.approx(expected)


def test_slot_reference_targets_sum_to_daily():
    total = sum(nutrition.slot_reference_target(PERSONS, SHARES, s) for s in SHARES)
    assert total == pytest.approx(135)


def test_slot_reference_target_without_persons():
    assert nutrition.slot_reference_target([], SHARES, "lunch") == 0


def test_protein_for_person():
    assert nutrition.protein_for_person(50, PERSONS[0]) == pytest.approx(60)
    assert nutrition.protein_for_person(50, PERSONS[1]) == pytest.approx(40)


def test_daily_protein_by_person_skips_empty_slots():
    totals = nutrition.daily_protein_by_person(PERSONS, [35, None, 50, 20, 0])
    assert totals == {1: pytest.approx(126), 2: pytest.approx(84)}


@pytest.mark.parametrize(
    "planned, target, status",
    [(152, 160, "ok"), (160, 160, "ok"), (151.9, 160, "warn"), (128, 160, "warn"), (127.9, 160, "low"), (0, 160, "low")],
)
def test_protein_status_thresholds(planned, target, status):
    assert nutrition.protein_status(planned, target) == status


def test_day_summary():
    summary = nutrition.day_summary(PERSONS, [40, 20, 50, 20, 55])  # 185 g per serving
    first, second = summary
    assert first.planned_g == pytest.approx(222) and first.percent == 139 and first.status == "ok"
    assert second.planned_g == pytest.approx(148) and second.percent == 135
    assert nutrition.percent_of_target(10, 0) == 0


def test_normalize():
    assert normalize_name("  Kuřecí   PRSA \t") == "kuřecí prsa"
    assert ingredient_key("Kuřecí prsa ", "g") == "kuřecí prsa|g"
