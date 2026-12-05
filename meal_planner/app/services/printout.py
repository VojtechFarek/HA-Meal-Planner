"""The printable week (A4 portrait list): per-meal notes and the "prepare ahead" list.

Built on top of planner.WeekView, so the printout always matches the planner screen.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

from .planner import SlotView, WeekView

DAY_SHORT = ("Po", "Út", "St", "Čt", "Pá", "So", "Ne")
# "zbytky ze středy": day names after "z/ze" (genitive)
DAY_FROM = ("z pondělí", "z úterý", "ze středy", "ze čtvrtka", "z pátku", "ze soboty", "z neděle")
SLOT_FROM = {"breakfast": "ze snídaně", "snack_am": "ze svačiny", "lunch": "z oběda",
             "snack_pm": "ze svačiny", "dinner": "z večeře"}
SLOT_NAME = {"breakfast": "snídaně", "snack_am": "svačina", "lunch": "oběd",
             "snack_pm": "svačina", "dinner": "večeře"}
# Rough meal times, only to say when advance prep is due ("Út večer").
MEAL_TIME = {"breakfast": time(7), "snack_am": time(10), "lunch": time(12),
             "snack_pm": time(15), "dinner": time(18)}


@dataclass
class PrintMeal:
    view: SlotView
    same_as_yesterday: bool = False  # breakfast/snack eaten the day before too
    leftover_from: str = ""  # "zbytky ze středy"


@dataclass
class PrepItem:
    due: datetime
    when: str  # "Út 1. 12. večer"
    action: str
    meal: str  # "St 2. 12. oběd"


def leftover_note(meal: SlotView) -> str:
    source = meal.source
    if source is None:
        return "zbytky"
    if source.date == meal.day:
        return f"zbytky {SLOT_FROM[source.slot_type]}"
    return f"zbytky {DAY_FROM[source.date.weekday()]}"


def _part_of_day(moment: datetime) -> str:
    if moment.hour < 11:
        return "ráno"
    if moment.hour < 17:
        return "odpoledne"
    return "večer"


def _when(due: datetime) -> str:
    """'Út 2. 6. večer'. Night-time deadlines (0-6 h) mean the evening before: you soak or
    thaw before going to bed, not at 3 am."""
    if due.hour < 6:
        return f"{_short(due.date() - timedelta(days=1))} večer"
    return f"{_short(due.date())} {_part_of_day(due)}"


def _short(day: date) -> str:
    return f"{DAY_SHORT[day.weekday()]} {day.day}. {day.month}."


def print_days(view: WeekView, main_slots: tuple[str, ...]) -> list[tuple[object, list[PrintMeal]]]:
    """Days with their meals, marking repeated breakfasts/snacks and leftovers."""
    days = []
    previous: dict[str, Optional[int]] = {}
    for day in view.days:
        meals = []
        current: dict[str, Optional[int]] = {}
        for v in day.slots:
            recipe_id = v.recipe.id if v.recipe else None
            current[v.slot_type] = recipe_id
            meal = PrintMeal(view=v)
            if v.is_leftover:
                meal.leftover_from = leftover_note(v)
            elif (recipe_id is not None and v.slot_type not in main_slots
                  and previous.get(v.slot_type) == recipe_id):
                meal.same_as_yesterday = True
            meals.append(meal)
        previous = current
        days.append((day, meals))
    return days


def prep_items(view: WeekView) -> list[PrepItem]:
    """Advance prep of the week's cooked meals, sorted by when to do it."""
    items = []
    for day in view.days:
        for v in day.slots:
            if v.recipe is None or v.is_leftover:
                continue
            meal_at = datetime.combine(v.day, MEAL_TIME[v.slot_type])
            for prep in v.recipe.advance_prep:
                due = meal_at - timedelta(hours=prep.hours_before)
                items.append(PrepItem(
                    due=due,
                    when=_when(due),
                    action=prep.action,
                    meal=f"{_short(v.day)} {SLOT_NAME[v.slot_type]}",
                ))
    items.sort(key=lambda i: i.due)
    return items
