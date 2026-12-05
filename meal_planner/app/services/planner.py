"""Week planning: rules, candidate scoring, the hybrid generator (SPEC §7.4)
and the week view model for the planner page.

Cooking days: on the household's cooking days the generator cooks (preferring
batch-friendly recipes); on other days a main slot first takes leftovers of a
recent batch, otherwise a quick meal.

The rule/scoring/generator code works on an in-memory PlanState so it is fast
(no AI: well under 2 s) and testable with a seeded RNG.
"""

from __future__ import annotations

import itertools
import random
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional, Sequence

from ..llm.base import disliked_in
from ..repositories import persons as persons_repo
from ..repositories import recipes as recipes_repo
from ..repositories import settings as settings_repo
from ..repositories import slots as slots_repo
from ..repositories.slots import Slot
from ..schemas import SLOT_TYPES, HouseholdSettings, Person, Recipe, RecipeRequest
from . import nutrition
from .batch import leftover_violations, slot_order

# Slots that can hold a main dish at all (dinner only with dinner_style "main").
MAIN_SLOTS = ("lunch", "dinner")
PROTEIN_TOLERANCE = 0.85

# Soft scoring weights (higher score = better).
PENALTY_SAME_PROTEIN_PREVIOUS_MAIN = 3.0
PENALTY_SAME_PROTEIN_YESTERDAY = 2.0
PENALTY_SAME_RECIPE_SAME_DAY = 3.0
PENALTY_SAME_RECIPE_YESTERDAY = 2.0
PENALTY_RECIPE_USE_NEARBY = 0.75  # breakfast/snack repeats within +-3 days
PENALTY_TAG_OVERLAP = 0.5
BONUS_FAVORITE = 1.0
BONUS_GOOD_RATING = 1.0
PENALTY_BAD_RATING = 2.0  # rating 1-2
BONUS_BATCH_ON_COOKING_DAY = 2.5
JITTER = 0.5
# Breakfasts and snacks: keep yesterday's recipe while the run is shorter than the setting.
# Must beat the protein/tag/nearby penalties a repeated recipe collects.
BONUS_CONTINUE_RUN = 6.0
SMALL_MEAL_SLOTS = ("breakfast", "snack_am", "snack_pm")


def week_start_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_dates(week_start: date) -> list[date]:
    return [week_start + timedelta(days=i) for i in range(7)]


# --- State ---------------------------------------------------------------------------

@dataclass
class PlanState:
    persons: list[Person]
    settings: HouseholdSettings
    recipes: dict[int, Recipe]  # every recipe referenced by a loaded slot + all saved ones
    candidates: dict[str, list[Recipe]]  # saved recipes by meal_type
    slots: dict[tuple[date, str], Slot]
    rng: random.Random = field(default_factory=random.Random)
    _temp_ids: itertools.count = field(default_factory=lambda: itertools.count(-1, -1))

    @classmethod
    def load(cls, conn: sqlite3.Connection, week_start: date, rng: Optional[random.Random] = None) -> "PlanState":
        settings = settings_repo.load(conn)
        margin = max(settings.no_repeat_days, settings.leftover_max_days, 1)
        loaded = slots_repo.list_range(
            conn, week_start - timedelta(days=margin), week_start + timedelta(days=6 + margin)
        )
        saved = recipes_repo.list_recipes(conn, status="saved")
        recipes = {r.id: r for r in saved}
        recipes.update(recipes_repo.get_many(conn, (s.recipe_id for s in loaded if s.recipe_id not in recipes)))
        candidates: dict[str, list[Recipe]] = {"breakfast": [], "snack": [], "main": [], "light": []}
        for recipe in saved:
            if not recipe.hidden:  # "Nechceme": never planned again
                for meal_type in recipe.meal_types:
                    candidates[meal_type].append(recipe)
        return cls(
            persons=persons_repo.list_persons(conn),
            settings=settings,
            recipes=recipes,
            candidates=candidates,
            slots={(s.date, s.slot_type): s for s in loaded if s.recipe_id is not None},
            rng=rng or random.Random(),
        )

    def recipe_at(self, day: date, slot_type: str) -> Optional[Recipe]:
        slot = self.slots.get((day, slot_type))
        return self.recipes.get(slot.recipe_id) if slot else None

    def place(self, day: date, slot_type: str, recipe: Recipe, source_id: Optional[int] = None) -> int:
        """Record a placement in memory with a temporary (negative) id; the caller persists it."""
        self.recipes.setdefault(recipe.id, recipe)
        temp_id = next(self._temp_ids)
        self.slots[(day, slot_type)] = Slot(
            id=temp_id, date=day, slot_type=slot_type, recipe_id=recipe.id, batch_source_slot_id=source_id
        )
        return temp_id

    def is_cooking_day(self, day: date) -> bool:
        days = self.settings.cooking_days
        return not days or day.weekday() in days

    def is_work_day(self, day: date) -> bool:
        days = self.settings.work_days
        return not days or day.weekday() in days

    def run_length(self, last_day: date, slot_type: str) -> int:
        """How many days in a row, ending on `last_day`, the same recipe is in this slot.
        A run never spans a switch between work days and days off."""
        recipe = self.recipe_at(last_day, slot_type)
        if recipe is None:
            return 0
        length, day = 1, last_day - timedelta(days=1)
        while length < 7 and self.is_work_day(day) == self.is_work_day(last_day):
            other = self.recipe_at(day, slot_type)
            if other is None or other.id != recipe.id:
                break
            length += 1
            day -= timedelta(days=1)
        return length

    def needs_portable_breakfast(self, day: date) -> bool:
        s = self.settings
        return s.portable_breakfast_on_work_days and day.weekday() in s.work_days

    def reference_target(self, slot_type: str) -> float:
        return nutrition.slot_reference_target(
            self.persons, self.settings.effective_slot_protein_share, slot_type
        )

    def fresh_meat_count(self, week_start: date, exclude: Optional[tuple[date, str]] = None) -> int:
        """Fresh meat/fish cooks in the Mon-Sun week. Leftovers don't count, so a
        batch counts once, in its source slot's week."""
        end = week_start + timedelta(days=6)
        count = 0
        for key, slot in self.slots.items():
            if key == exclude or slot.is_leftover or not (week_start <= slot.date <= end):
                continue
            recipe = self.recipes.get(slot.recipe_id)
            if recipe and recipe.is_fresh_meat_fish:
                count += 1
        return count

    def leftover_count(self, source_id: int) -> int:
        return sum(1 for s in self.slots.values() if s.batch_source_slot_id == source_id)

    def previous_main(self, day: date, slot_type: str) -> Optional[Recipe]:
        """The recipe in the closest earlier main slot (within 1 day)."""
        if slot_type == "dinner":
            return self.recipe_at(day, "lunch")
        prev_day = day - timedelta(days=1)
        return self.recipe_at(prev_day, "dinner") or self.recipe_at(prev_day, "lunch")

    def next_main(self, day: date, slot_type: str) -> Optional[Recipe]:
        if slot_type == "lunch":
            return self.recipe_at(day, "dinner")
        next_day = day + timedelta(days=1)
        return self.recipe_at(next_day, "lunch") or self.recipe_at(next_day, "dinner")


# --- Rules & scoring ---------------------------------------------------------------------

def violations(state: PlanState, day: date, slot_type: str, recipe: Recipe) -> list[str]:
    """Hard-rule violations (Czech), empty if the recipe may go in this slot."""
    problems = []
    is_main = slot_type in state.settings.main_slots
    if state.settings.meal_type_for(slot_type) not in recipe.meal_types:
        problems.append("Nehodí se do tohoto políčka.")
    if is_main and state.settings.no_repeat_days > 0:
        window = state.settings.no_repeat_days
        for (other_day, other_type), slot in state.slots.items():
            if (other_day, other_type) == (day, slot_type) or slot.is_leftover:
                continue
            if slot.recipe_id == recipe.id and abs((other_day - day).days) < window:
                problems.append(f"Opakuje se do {window} dnů.")
                break
    if recipe.is_fresh_meat_fish:
        week_start = week_start_of(day)
        used = state.fresh_meat_count(week_start, exclude=(day, slot_type))
        limit = state.settings.fridge_max_fresh_meat_per_week
        if used >= limit:
            problems.append(f"Překročí limit čerstvého masa ({used}/{limit}).")
    need = PROTEIN_TOLERANCE * state.reference_target(slot_type)
    if recipe.protein_per_serving_g < need:
        problems.append(f"Málo bílkovin ({recipe.protein_per_serving_g:g} g z {need:.0f} g).")
    if is_main and not state.is_cooking_day(day):
        limit = state.settings.quick_meal_max_mins
        if recipe.total_time_mins > limit:
            problems.append(f"Na nevařící den moc dlouhé ({recipe.total_time_mins} min, max. {limit}).")
    disliked = disliked_in(recipe, state.settings.disliked_ingredients)
    if disliked:
        problems.append(f"Obsahuje neoblíbené ({', '.join(disliked)}).")
    if slot_type == "breakfast" and not recipe.portable and state.needs_portable_breakfast(day):
        problems.append("Nedá se vzít s sebou do práce.")
    return problems


def score(state: PlanState, day: date, slot_type: str, recipe: Recipe) -> float:
    """Soft preferences, without jitter. Higher is better."""
    value = 0.0
    yesterday = day - timedelta(days=1)

    main_slots = state.settings.main_slots
    if slot_type in main_slots:
        prev = state.previous_main(day, slot_type)
        if prev and prev.main_protein == recipe.main_protein:
            value -= PENALTY_SAME_PROTEIN_PREVIOUS_MAIN
        if recipe.batch_friendly and state.settings.cooking_days and state.is_cooking_day(day):
            value += BONUS_BATCH_ON_COOKING_DAY
    same_type_yesterday = state.recipe_at(yesterday, slot_type)
    if same_type_yesterday and same_type_yesterday.main_protein == recipe.main_protein:
        value -= PENALTY_SAME_PROTEIN_YESTERDAY

    if slot_type not in main_slots:
        # Breakfasts, snacks and light dinners may repeat, but variety is still nicer.
        for other_type in SLOT_TYPES:
            if other_type != slot_type:
                other = state.recipe_at(day, other_type)
                if other and other.id == recipe.id:
                    value -= PENALTY_SAME_RECIPE_SAME_DAY
        continuing = same_type_yesterday is not None and same_type_yesterday.id == recipe.id
        run_days = state.settings.small_meal_run_days if slot_type in SMALL_MEAL_SLOTS else 1
        if continuing:
            if (run_days > 1 and state.is_work_day(yesterday) == state.is_work_day(day)
                    and state.run_length(yesterday, slot_type) < run_days):
                value += BONUS_CONTINUE_RUN  # same breakfast/snack a few days in a row
            else:
                value -= PENALTY_SAME_RECIPE_YESTERDAY
        for offset in range(-3, 4):
            if offset == 0:
                continue
            for other_type in SLOT_TYPES:
                other = state.recipe_at(day + timedelta(days=offset), other_type)
                if other and other.id == recipe.id:
                    value -= PENALTY_RECIPE_USE_NEARBY

    tags = set(recipe.tags)
    if tags:
        for other_type in SLOT_TYPES:
            if other_type == slot_type:
                continue
            other = state.recipe_at(day, other_type)
            if other:
                value -= PENALTY_TAG_OVERLAP * len(tags & set(other.tags))

    if recipe.is_favorite:
        value += BONUS_FAVORITE
    if recipe.rating is not None and recipe.rating >= 4:
        value += BONUS_GOOD_RATING
    if recipe.rating is not None and recipe.rating <= 2:
        value -= PENALTY_BAD_RATING
    return value


@dataclass(frozen=True)
class Candidate:
    recipe: Recipe
    score: float
    violations: list[str]

    @property
    def ok(self) -> bool:
        return not self.violations


def rank_candidates(state: PlanState, day: date, slot_type: str) -> list[Candidate]:
    """All saved recipes of the slot's meal type: rule-abiding first, then by score."""
    ranked = []
    for recipe in state.candidates.get(state.settings.meal_type_for(slot_type), []):
        ranked.append(
            Candidate(
                recipe=recipe,
                score=score(state, day, slot_type, recipe) + state.rng.uniform(0, JITTER),
                violations=violations(state, day, slot_type, recipe),
            )
        )
    ranked.sort(key=lambda c: (not c.ok, -c.score, c.recipe.id))
    return ranked


def why_unfilled(ranked: Sequence[Candidate]) -> str:
    if not ranked:
        return "V kuchařce není žádný uložený recept tohoto typu."
    kinds = []
    for candidate in ranked:
        for problem in candidate.violations:
            kind = problem.split(" (")[0].rstrip(".")
            if kind not in kinds:
                kinds.append(kind)
    return "Žádný recept nesplňuje pravidla: " + "; ".join(kinds).lower() + "."


def leftover_source_for(state: PlanState, day: date, slot_type: str) -> Optional[Slot]:
    """A batch cooked recently that still has portions left for this slot."""
    max_days = state.settings.leftover_max_days
    capacity = state.settings.batch_max_leftovers
    previous = state.previous_main(day, slot_type)
    options = []
    for slot in state.slots.values():
        if slot.is_leftover or slot.slot_type not in MAIN_SLOTS:
            continue
        recipe = state.recipes.get(slot.recipe_id)
        if leftover_violations(slot, recipe, day, slot_type, max_days, state.settings.main_slots):
            continue
        if state.leftover_count(slot.id) >= capacity:
            continue
        same_as_previous = previous is not None and previous.id == slot.recipe_id
        # Variety first, then eat the oldest batch first.
        options.append(((same_as_previous, slot_order(slot.date, slot.slot_type)), slot))
    if not options:
        return None
    options.sort(key=lambda pair: pair[0])
    return options[0][1]


# --- Generator ----------------------------------------------------------------------------

SLOT_LABELS_CZ = {
    "breakfast": "snídaně",
    "snack_am": "dopolední svačina",
    "lunch": "oběd",
    "snack_pm": "odpolední svačina",
    "dinner": "večeře",
}
DAY_NAMES_CZ = ("Po", "Út", "St", "Čt", "Pá", "So", "Ne")


def slot_label(day: date, slot_type: str) -> str:
    return f"{DAY_NAMES_CZ[day.weekday()]} {day.day}. {day.month}. – {SLOT_LABELS_CZ[slot_type]}"


@dataclass(frozen=True)
class Placement:
    day: date
    slot_type: str
    recipe_id: int
    temp_id: int
    source_id: Optional[int] = None  # leftover of this slot (real or temporary id)


@dataclass
class GenerateResult:
    placed: list[Placement] = field(default_factory=list)
    ai_queue: list[tuple[date, str]] = field(default_factory=list)
    unfilled: list[tuple[date, str, str]] = field(default_factory=list)

    @property
    def leftovers(self) -> int:
        return sum(1 for p in self.placed if p.source_id is not None)


def ai_used_this_week(state: PlanState, week_start: date) -> int:
    """Slots in the week holding AI recipes (cooks only, not leftovers)."""
    end = week_start + timedelta(days=6)
    count = 0
    for slot in state.slots.values():
        if week_start <= slot.date <= end and not slot.is_leftover:
            recipe = state.recipes.get(slot.recipe_id)
            if recipe and recipe.source == "ai":
                count += 1
    return count


def generate(state: PlanState, week_start: date, *, ai_enabled: bool) -> GenerateResult:
    """Fill empty slots of the week in chronological order (in memory).

    Main slots on non-cooking days first take leftovers of a recent batch.
    Slots where AI should be used end up in `ai_queue`: the quota slots, chosen
    at random among empty main slots on cooking days, and slots no cookbook
    recipe can fill.
    """
    result = GenerateResult()
    main_slots = state.settings.main_slots
    empty = [(d, t) for d in week_dates(week_start) for t in SLOT_TYPES if (d, t) not in state.slots]

    quota_slots: set[tuple[date, str]] = set()
    if ai_enabled:
        quota = max(0, state.settings.new_ai_recipes_per_week - ai_used_this_week(state, week_start))
        cooking_mains = [k for k in empty if k[1] in main_slots and state.is_cooking_day(k[0])]
        quota_slots = set(state.rng.sample(cooking_mains, min(quota, len(cooking_mains))))

    for day, slot_type in empty:
        if (day, slot_type) in quota_slots:
            result.ai_queue.append((day, slot_type))
            continue
        if slot_type in main_slots and not state.is_cooking_day(day):
            source = leftover_source_for(state, day, slot_type)
            if source is not None:
                recipe = state.recipes[source.recipe_id]
                temp_id = state.place(day, slot_type, recipe, source_id=source.id)
                result.placed.append(Placement(day, slot_type, recipe.id, temp_id, source.id))
                continue
        ranked = rank_candidates(state, day, slot_type)
        best = ranked[0] if ranked and ranked[0].ok else None
        if best:
            temp_id = state.place(day, slot_type, best.recipe)
            result.placed.append(Placement(day, slot_type, best.recipe.id, temp_id))
            continue
        # Nothing may be cooked here (e.g. fridge budget used up): eat leftovers if any.
        source = leftover_source_for(state, day, slot_type) if slot_type in main_slots else None
        if source is not None:
            recipe = state.recipes[source.recipe_id]
            temp_id = state.place(day, slot_type, recipe, source_id=source.id)
            result.placed.append(Placement(day, slot_type, recipe.id, temp_id, source.id))
        elif ai_enabled:
            result.ai_queue.append((day, slot_type))
        else:
            result.unfilled.append((day, slot_type, why_unfilled(ranked)))
    return result


def persist_placements(conn: sqlite3.Connection, placed: Sequence[Placement]) -> None:
    """Write placements in order; temporary source ids map to the new real ids."""
    real_ids: dict[int, int] = {}
    for p in placed:
        source_id = p.source_id
        if source_id is not None and source_id < 0:
            source_id = real_ids[source_id]
        real_ids[p.temp_id] = slots_repo.upsert(conn, p.day, p.slot_type, p.recipe_id, source_id)


def build_ai_request(
    state: PlanState, day: date, slot_type: str, hint: str = "", avoid_titles: Sequence[str] = ()
) -> RecipeRequest:
    week_start = week_start_of(day)
    is_main = slot_type in state.settings.main_slots
    avoid = []
    if is_main:
        for neighbour in (state.previous_main(day, slot_type), state.next_main(day, slot_type)):
            if neighbour and neighbour.main_protein not in avoid and neighbour.main_protein != "jine":
                avoid.append(neighbour.main_protein)
    fresh_allowed = (
        state.fresh_meat_count(week_start, exclude=(day, slot_type))
        < state.settings.fridge_max_fresh_meat_per_week
    )
    cooking = state.is_cooking_day(day)
    return RecipeRequest(
        meal_type=state.settings.meal_type_for(slot_type),
        protein_target_g=max(1.0, round(state.reference_target(slot_type), 1)),
        avoid_main_proteins=avoid,
        fresh_meat_allowed=fresh_allowed,
        max_total_time_mins=None if (cooking or not is_main) else state.settings.quick_meal_max_mins,
        batch_friendly=is_main and cooking and bool(state.settings.cooking_days),
        portable=slot_type == "breakfast" and state.needs_portable_breakfast(day),
        food_style=state.settings.food_style,
        disliked_ingredients=list(state.settings.disliked_ingredients),
        hint=hint[:300],
        avoid_titles=list(avoid_titles),
    )


# --- Week view ------------------------------------------------------------------------------

@dataclass
class SlotView:
    day: date
    slot_type: str
    slot: Optional[Slot]
    recipe: Optional[Recipe]
    protein_by_person: list[tuple[str, float]]
    source: Optional[Slot] = None  # when this is a leftover
    is_main: bool = False  # takes a main dish (and can get leftovers)
    leftovers: list[Slot] = field(default_factory=list)  # when this is a source

    @property
    def is_leftover(self) -> bool:
        return bool(self.slot and self.slot.is_leftover)

    @property
    def key(self) -> str:
        return f"{self.day.isoformat()}-{self.slot_type}"


@dataclass
class DayView:
    day: date
    slots: list[SlotView]
    protein: list[nutrition.PersonDay]
    is_cooking_day: bool = True


@dataclass
class WeekView:
    week_start: date
    days: list[DayView]
    persons: list[Person]
    fridge_used: int
    fridge_max: int
    today: date
    cooking_days_set: bool = False

    @property
    def prev_week(self) -> date:
        return self.week_start - timedelta(days=7)

    @property
    def next_week(self) -> date:
        return self.week_start + timedelta(days=7)

    @property
    def week_end(self) -> date:
        return self.week_start + timedelta(days=6)


def build_week_view(conn: sqlite3.Connection, week_start: date, today: date) -> WeekView:
    state = PlanState.load(conn, week_start)
    by_id = {s.id: s for s in state.slots.values()}
    leftovers_by_source: dict[int, list[Slot]] = {}
    for slot in state.slots.values():
        if slot.batch_source_slot_id is not None:
            leftovers_by_source.setdefault(slot.batch_source_slot_id, []).append(slot)

    days = []
    for day in week_dates(week_start):
        views = []
        for slot_type in SLOT_TYPES:
            slot = state.slots.get((day, slot_type))
            recipe = state.recipes.get(slot.recipe_id) if slot else None
            source = None
            if slot and slot.batch_source_slot_id is not None:
                source = by_id.get(slot.batch_source_slot_id) or slots_repo.get_by_id(conn, slot.batch_source_slot_id)
            views.append(
                SlotView(
                    day=day,
                    slot_type=slot_type,
                    slot=slot,
                    recipe=recipe,
                    protein_by_person=[
                        (p.name, nutrition.protein_for_person(recipe.protein_per_serving_g, p)) for p in state.persons
                    ] if recipe else [],
                    source=source,
                    is_main=slot_type in state.settings.main_slots,
                    leftovers=sorted(
                        leftovers_by_source.get(slot.id, []) if slot else [],
                        key=lambda s: slot_order(s.date, s.slot_type),
                    ),
                )
            )
        protein = nutrition.day_summary(
            state.persons, [v.recipe.protein_per_serving_g if v.recipe else None for v in views]
        )
        days.append(DayView(day=day, slots=views, protein=protein, is_cooking_day=state.is_cooking_day(day)))

    return WeekView(
        week_start=week_start,
        days=days,
        persons=state.persons,
        fridge_used=state.fresh_meat_count(week_start),
        fridge_max=state.settings.fridge_max_fresh_meat_per_week,
        today=today,
        cooking_days_set=bool(state.settings.cooking_days),
    )
