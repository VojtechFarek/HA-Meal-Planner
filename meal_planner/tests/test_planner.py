"""Generator hard rules, determinism, fridge budget and batch cooking (SPEC §7.4, §7.5)."""

from __future__ import annotations

import random
import time
from datetime import date, timedelta

import pytest

from app.db import init_db
from app.repositories import recipes as recipes_repo
from app.repositories import settings as settings_repo
from app.repositories import slots as slots_repo
from app.schemas import SLOT_TYPES, HouseholdSettings, Person, RecipeIn
from app.services import batch, planner

WEEK = date(2026, 6, 1)  # a Monday
assert WEEK.weekday() == 0


@pytest.fixture
def conn(tmp_path):
    database = init_db(tmp_path / "test.db")
    with database.connection() as c:
        yield c


def _main(title: str, *, fresh: bool = False, batch_friendly: bool = False, protein: float = 45,
          main_protein: str = "lusteniny", tags=(), favorite=False, rating=None) -> RecipeIn:
    category = "maso_ryby" if fresh else "trvanlive"
    return RecipeIn.model_validate({
        "title": title, "meal_type": "main", "servings": 2, "prep_time_mins": 5, "cook_time_mins": 10,
        "protein_per_serving_g": protein, "calories_per_serving": 600, "main_protein": main_protein,
        "tags": list(tags), "batch_friendly": batch_friendly, "instructions": "", "advance_prep": [],
        "ingredients": [{"name": f"{title} surovina", "quantity": 100, "unit": "g", "category": category}],
        "is_favorite": favorite, "rating": rating,
    })


def _only_recipes(conn, *recipes: RecipeIn) -> list[int]:
    """Replace the seed cookbook with the given recipes (+ keep breakfast/snack seeds)."""
    conn.execute("DELETE FROM recipes WHERE meal_type = 'main'")
    return [recipes_repo.create(conn, r, status="saved", source="manual") for r in recipes]


def _generate(conn, *, seed=1, ai=False, week=WEEK):
    state = planner.PlanState.load(conn, week, rng=random.Random(seed))
    result = planner.generate(state, week, ai_enabled=ai)
    planner.persist_placements(conn, result.placed)
    return result


def _week_slots(conn, week=WEEK):
    return {(s.date, s.slot_type): s for s in slots_repo.list_range(conn, week, week + timedelta(days=6))}


# --- Generator from seeds (Phase 3 "done when") ----------------------------------------------

def test_no_ai_week_from_seeds(conn):
    started = time.perf_counter()
    result = _generate(conn)
    elapsed = time.perf_counter() - started
    assert elapsed < 2

    slots = _week_slots(conn)
    for day in planner.week_dates(WEEK):
        for slot_type in ("breakfast", "snack_am", "snack_pm"):
            assert (day, slot_type) in slots
    mains = {k: s for k, s in slots.items() if k[1] in ("lunch", "dinner")}
    cooks = [s for s in mains.values() if not s.is_leftover]
    leftovers = [s for s in mains.values() if s.is_leftover]
    assert len({s.recipe_id for s in cooks}) == len(cooks)  # no repeat within 7 days
    assert len(leftovers) >= 4
    # Cold start: only Tuesday has no earlier batch and no quick meal left.
    assert [(d.weekday(), st) for d, st, _r in result.unfilled] == [(1, "lunch"), (1, "dinner")]
    assert all(reason for *_x, reason in result.unfilled)
    assert result.ai_queue == []

    state = planner.PlanState.load(conn, WEEK)
    assert state.fresh_meat_count(WEEK) <= 3
    _assert_week_follows_cooking_rules(state, WEEK)

    # The next week starts on the weekend's batches and fills completely.
    next_week = WEEK + timedelta(days=7)
    result = _generate(conn, week=next_week)
    assert result.unfilled == []
    assert len(_week_slots(conn, next_week)) == 35
    _assert_week_follows_cooking_rules(planner.PlanState.load(conn, next_week), next_week)


def _assert_week_follows_cooking_rules(state, week):
    by_id = {s.id: s for s in state.slots.values()}
    for day in planner.week_dates(week):
        for slot_type in ("lunch", "dinner"):
            slot = state.slots.get((day, slot_type))
            if slot is None:
                continue
            recipe = state.recipes[slot.recipe_id]
            if slot.is_leftover:
                source = by_id[slot.batch_source_slot_id]
                assert not batch.leftover_violations(source, recipe, day, slot_type, 3)
                assert state.leftover_count(source.id) <= state.settings.batch_max_leftovers
            elif not state.is_cooking_day(day):
                assert recipe.total_time_mins <= state.settings.quick_meal_max_mins, (day, recipe.title)


def test_generator_is_deterministic_with_seed(tmp_path):
    def run(seed):
        database = init_db(tmp_path / f"db{seed}-{random.random()}.db")
        with database.connection() as c:
            _generate(c, seed=seed)
            return sorted((k[0].isoformat(), k[1], s.recipe_id) for k, s in _week_slots(c).items())

    assert run(42) == run(42)


def test_generator_keeps_existing_slots(conn):
    lentils = recipes_repo.list_recipes(conn, meal_type="main")[0]
    slots_repo.upsert(conn, WEEK, "lunch", lentils.id)
    _generate(conn)
    assert slots_repo.get(conn, WEEK, "lunch").recipe_id == lentils.id


def test_generator_ignores_drafts(conn):
    conn.execute("UPDATE recipes SET status = 'draft' WHERE meal_type = 'snack'")
    result = _generate(conn)
    snack_unfilled = [u for u in result.unfilled if u[1].startswith("snack")]
    assert len(snack_unfilled) == 14
    assert "žádný uložený recept" in snack_unfilled[0][2]


# --- Hard rules ---------------------------------------------------------------------------------

def test_no_repeat_counts_previous_week(conn):
    a, b = _only_recipes(conn, _main("A"), _main("B"))
    # A was cooked last Sunday: it can't be used again until next Sunday.
    slots_repo.upsert(conn, WEEK - timedelta(days=1), "dinner", a)
    _generate(conn)
    slots = _week_slots(conn)
    assert slots[(WEEK, "lunch")].recipe_id == b
    a_days = [k[0] for k, s in slots.items() if s.recipe_id == a]
    assert a_days and min(a_days) >= WEEK + timedelta(days=6)


def test_no_repeat_looks_forward(conn):
    a, b = _only_recipes(conn, _main("A"), _main("B"))
    slots_repo.upsert(conn, WEEK + timedelta(days=3), "lunch", a)
    state = planner.PlanState.load(conn, WEEK)
    recipe_a = state.recipes[a]
    assert planner.violations(state, WEEK, "lunch", recipe_a)
    assert not planner.violations(state, WEEK - timedelta(days=4), "lunch", recipe_a)


def test_leftovers_dont_count_as_uses(conn):
    a, _b = _only_recipes(conn, _main("A", batch_friendly=True), _main("B"))
    source = slots_repo.upsert(conn, WEEK, "lunch", a)
    batch.link_leftover(conn, source, WEEK + timedelta(days=1), "lunch", 3)
    state = planner.PlanState.load(conn, WEEK)
    # Only the cook on Monday counts: next Monday is allowed again.
    assert not planner.violations(state, WEEK + timedelta(days=7), "lunch", state.recipes[a])


def _runs(ids):
    """[a, a, a, b, b] -> [3, 2]"""
    runs = []
    for i, x in enumerate(ids):
        if i and ids[i - 1] == x:
            runs[-1] += 1
        else:
            runs.append(1)
    return runs


def test_breakfast_and_snacks_repeat_in_short_runs(conn):
    """Default: the same breakfast/snack up to 3 days in a row; a new run at the weekend."""
    result = _generate(conn)
    slots = _week_slots(conn)
    days = planner.week_dates(WEEK)
    state = planner.PlanState.load(conn, WEEK)
    breakfast_ids = [slots[(d, "breakfast")].recipe_id for d in days]
    # Work days: only breakfasts you can take to work.
    assert all(state.recipes[i].portable for i in breakfast_ids[:5])
    assert _runs(breakfast_ids[:5]) == [3, 2]
    assert breakfast_ids[5] != breakfast_ids[4]  # Saturday starts a new one
    for slot_type in ("breakfast", "snack_am", "snack_pm"):
        ids = [slots[(d, slot_type)].recipe_id for d in days]
        assert max(_runs(ids)) <= 3
        assert ids[5] != ids[4]  # work week -> weekend boundary
    for day in days:
        assert slots[(day, "snack_am")].recipe_id != slots[(day, "snack_pm")].recipe_id
    assert not [u for u in result.unfilled if u[1] not in ("lunch", "dinner")]


def test_run_length_one_changes_daily(conn):
    settings_repo.save(conn, HouseholdSettings(small_meal_run_days=1))
    _generate(conn)
    slots = _week_slots(conn)
    for slot_type in ("breakfast", "snack_am", "snack_pm"):
        ids = [slots[(d, slot_type)].recipe_id for d in planner.week_dates(WEEK)]
        assert all(x != y for x, y in zip(ids, ids[1:])), slot_type


def test_run_continues_into_next_week_only_within_same_day_kind(conn):
    _generate(conn)
    _generate(conn, week=WEEK + timedelta(days=7))
    slots = _week_slots(conn, week=WEEK + timedelta(days=7))
    sunday = _week_slots(conn)[(WEEK + timedelta(days=6), "breakfast")].recipe_id
    assert slots[(WEEK + timedelta(days=7), "breakfast")].recipe_id != sunday  # Sun off -> Mon work


def test_run_length_respects_work_days(conn):
    state = planner.PlanState.load(conn, WEEK)
    recipe = next(iter(state.candidates["breakfast"]))
    for offset in range(7):  # Mon..Sun the same breakfast
        state.place(WEEK + timedelta(days=offset), "breakfast", recipe)
    assert state.run_length(WEEK + timedelta(days=4), "breakfast") == 5  # Mon-Fri
    assert state.run_length(WEEK + timedelta(days=6), "breakfast") == 2  # Sat-Sun only


def test_protein_floor(conn):
    weak, strong = _only_recipes(conn, _main("Slabé", protein=30), _main("Silné", protein=45))
    state = planner.PlanState.load(conn, WEEK)
    # dinner reference: 135 x 0.30 = 40.5; 0.85 x 40.5 = 34.4
    assert any("bílkovin" in v for v in planner.violations(state, WEEK, "dinner", state.recipes[weak]))
    assert not planner.violations(state, WEEK, "dinner", state.recipes[strong])


def test_soft_score_prefers_protein_variety_and_favorites(conn):
    chicken, chicken2, fish, fav = _only_recipes(
        conn,
        _main("Kuře 1", main_protein="kure"),
        _main("Kuře 2", main_protein="kure"),
        _main("Ryba", main_protein="ryba"),
        _main("Oblíbené", main_protein="vejce", favorite=True, rating=5),
    )
    slots_repo.upsert(conn, WEEK, "lunch", chicken)
    state = planner.PlanState.load(conn, WEEK)
    r = state.recipes
    assert planner.score(state, WEEK, "dinner", r[chicken2]) < planner.score(state, WEEK, "dinner", r[fish])
    assert planner.score(state, WEEK, "dinner", r[fav]) > planner.score(state, WEEK, "dinner", r[fish])


def test_rank_shows_violations_instead_of_hiding(conn):
    a, b = _only_recipes(conn, _main("A"), _main("B"))
    slots_repo.upsert(conn, WEEK, "lunch", a)
    state = planner.PlanState.load(conn, WEEK, rng=random.Random(1))
    ranked = planner.rank_candidates(state, WEEK, "dinner")
    assert [c.recipe.id for c in ranked] == [b, a]
    assert ranked[0].ok and not ranked[1].ok


# --- Fridge budget ------------------------------------------------------------------------------

def test_fridge_budget_limits_generator(conn):
    ids = _only_recipes(conn, *[_main(f"Maso {i}", fresh=True, main_protein="kure") for i in range(6)])
    settings_repo.save(conn, HouseholdSettings(fridge_max_fresh_meat_per_week=2))
    result = _generate(conn)
    mains = [s for k, s in _week_slots(conn).items() if k[1] in ("lunch", "dinner")]
    assert len(mains) == 2
    assert {s.recipe_id for s in mains} <= set(ids)
    assert any("limit čerstvého masa" in reason for *_x, reason in result.unfilled)


def test_batch_counts_once_against_fridge_budget(conn):
    meat, = _only_recipes(conn, _main("Guláš", fresh=True, batch_friendly=True, main_protein="hovezi"))
    source = slots_repo.upsert(conn, WEEK, "lunch", meat)
    batch.link_leftover(conn, source, WEEK, "dinner", 3)
    batch.link_leftover(conn, source, WEEK + timedelta(days=1), "lunch", 3)
    state = planner.PlanState.load(conn, WEEK)
    assert state.fresh_meat_count(WEEK) == 1


def test_batch_counts_in_source_week_only(conn):
    meat, = _only_recipes(conn, _main("Guláš", fresh=True, batch_friendly=True))
    sunday = WEEK + timedelta(days=6)
    source = slots_repo.upsert(conn, sunday, "dinner", meat)
    batch.link_leftover(conn, source, sunday + timedelta(days=1), "lunch", 3)
    next_week = WEEK + timedelta(days=7)
    assert planner.PlanState.load(conn, WEEK).fresh_meat_count(WEEK) == 1
    assert planner.PlanState.load(conn, next_week).fresh_meat_count(next_week) == 0


# --- AI planning ------------------------------------------------------------------------------------

def test_ai_quota_and_fallback_queue(conn):
    _only_recipes(conn, _main("A"), _main("B"))
    settings_repo.save(conn, HouseholdSettings(new_ai_recipes_per_week=2))
    result = _generate(conn, ai=True)
    # 14 main slots: 2 quota + every slot the two cookbook recipes can't fill.
    assert len(result.ai_queue) == 12
    assert all(st in ("lunch", "dinner") for _d, st in result.ai_queue)
    assert result.unfilled == []


def test_ai_request_reflects_context(conn):
    meat = _only_recipes(conn, *[_main(f"Maso {i}", fresh=True, main_protein="kure") for i in range(3)])
    for i, rid in enumerate(meat):
        slots_repo.upsert(conn, WEEK + timedelta(days=i), "lunch", rid)
    state = planner.PlanState.load(conn, WEEK)
    req = planner.build_ai_request(state, WEEK + timedelta(days=2), "dinner", hint="něco s rybou",
                                   avoid_titles=["X"])
    assert req.meal_type == "main"
    assert req.fresh_meat_allowed is False
    assert req.avoid_main_proteins == ["kure"]
    assert req.protein_target_g == pytest.approx(40.5)
    assert req.hint == "něco s rybou" and req.avoid_titles == ["X"]


# --- Batch rules ------------------------------------------------------------------------------------

def _slot(day, slot_type, leftover_of=None):
    return slots_repo.Slot(id=1, date=day, slot_type=slot_type, recipe_id=1, batch_source_slot_id=leftover_of)


@pytest.mark.parametrize(
    "target_day_offset, target_type, ok",
    [
        (0, "dinner", True),  # same day, later
        (1, "lunch", True),
        (3, "dinner", True),  # 3 days later is allowed
        (4, "lunch", False),  # too late
        (0, "lunch", False),  # not after the source
        (-1, "dinner", False),
        (1, "breakfast", False),  # main slots only
        (1, "snack_pm", False),
    ],
)
def test_leftover_rules(target_day_offset, target_type, ok):
    recipe = _main("Chilli", batch_friendly=True)
    from app.schemas import Recipe

    full = Recipe(**recipe.model_dump(), id=1, status="saved", source="seed", created_at="", updated_at="")
    problems = batch.leftover_violations(
        _slot(WEEK, "lunch"), full, WEEK + timedelta(days=target_day_offset), target_type, 3
    )
    assert (not problems) == ok


def test_only_batch_friendly_mains_can_be_source(conn):
    plain, = _only_recipes(conn, _main("Bez zásoby"))
    source = slots_repo.upsert(conn, WEEK, "lunch", plain)
    with pytest.raises(ValueError, match="zásoby"):
        batch.link_leftover(conn, source, WEEK, "dinner", 3)


def test_leftover_cannot_be_a_source(conn):
    chilli, = _only_recipes(conn, _main("Chilli", batch_friendly=True))
    source = slots_repo.upsert(conn, WEEK, "lunch", chilli)
    leftover = batch.link_leftover(conn, source, WEEK, "dinner", 3)
    with pytest.raises(ValueError):
        batch.link_leftover(conn, leftover, WEEK + timedelta(days=1), "lunch", 3)


def test_leftover_into_next_week(conn):
    chilli, = _only_recipes(conn, _main("Chilli", batch_friendly=True))
    sunday = WEEK + timedelta(days=6)
    source = slots_repo.upsert(conn, sunday, "lunch", chilli)
    leftover_id = batch.link_leftover(conn, source, sunday + timedelta(days=2), "dinner", 3)
    leftover = slots_repo.get_by_id(conn, leftover_id)
    assert leftover.recipe_id == chilli and leftover.batch_source_slot_id == source
    sources = batch.eligible_sources(conn, sunday + timedelta(days=1), "lunch", 3)
    assert [s.id for s, _r in sources] == [source]


def test_shopping_scale():
    persons = [
        Person(id=1, name="A", daily_protein_target_g=160, portion_factor=1.2),
        Person(id=2, name="B", daily_protein_target_g=110, portion_factor=0.8),
    ]
    assert batch.shopping_scale(0, persons) == pytest.approx(2.0)
    assert batch.shopping_scale(2, persons) == pytest.approx(6.0)


def test_clearing_source_clears_leftovers(conn):
    chilli, other = _only_recipes(conn, _main("Chilli", batch_friendly=True), _main("Jiné"))
    source = slots_repo.upsert(conn, WEEK, "lunch", chilli)
    batch.link_leftover(conn, source, WEEK, "dinner", 3)
    batch.link_leftover(conn, source, WEEK + timedelta(days=1), "dinner", 3)
    assert len(batch.leftovers_for_confirm(conn, WEEK, "lunch")) == 2
    cleared = batch.clear_slot(conn, slots_repo.get(conn, WEEK, "lunch"))
    assert len(cleared) == 2
    assert _week_slots(conn) == {}


def test_swapping_source_clears_leftovers(conn):
    chilli, other = _only_recipes(conn, _main("Chilli", batch_friendly=True), _main("Jiné"))
    source = slots_repo.upsert(conn, WEEK, "lunch", chilli)
    batch.link_leftover(conn, source, WEEK, "dinner", 3)
    batch.set_recipe(conn, WEEK, "lunch", other)
    slots = _week_slots(conn)
    assert slots[(WEEK, "lunch")].recipe_id == other
    assert (WEEK, "dinner") not in slots


def test_swapping_leftover_just_unlinks(conn):
    chilli, other = _only_recipes(conn, _main("Chilli", batch_friendly=True), _main("Jiné"))
    source = slots_repo.upsert(conn, WEEK, "lunch", chilli)
    batch.link_leftover(conn, source, WEEK, "dinner", 3)
    batch.set_recipe(conn, WEEK, "dinner", other)
    slots = _week_slots(conn)
    assert slots[(WEEK, "lunch")].recipe_id == chilli
    assert slots[(WEEK, "dinner")].recipe_id == other
    assert slots[(WEEK, "dinner")].batch_source_slot_id is None


# --- Week view -----------------------------------------------------------------------------------------

def test_week_view(conn):
    chilli, = _only_recipes(conn, _main("Chilli", batch_friendly=True, fresh=True, protein=50))
    source = slots_repo.upsert(conn, WEEK, "lunch", chilli)
    batch.link_leftover(conn, source, WEEK, "dinner", 3)
    view = planner.build_week_view(conn, WEEK, today=WEEK)
    monday = view.days[0]
    lunch, dinner = monday.slots[2], monday.slots[4]
    assert [d.day for d in view.days] == planner.week_dates(WEEK)
    assert lunch.leftovers and lunch.leftovers[0].slot_type == "dinner"
    assert dinner.is_leftover and dinner.source.slot_type == "lunch"
    assert lunch.protein_by_person == [("Osoba 1", pytest.approx(60)), ("Osoba 2", pytest.approx(40))]
    assert monday.protein[0].planned_g == pytest.approx(120)  # leftovers are eaten too
    assert view.fridge_used == 1 and view.fridge_max == 3
    assert [s.slot_type for s in monday.slots] == list(SLOT_TYPES)
