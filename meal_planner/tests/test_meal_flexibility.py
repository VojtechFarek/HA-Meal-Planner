"""Recipes that fit several meal types ("Hodí se také jako")."""

from __future__ import annotations

import random
from datetime import date, timedelta

from app.repositories import recipes as recipes_repo
from app.repositories import slots as slots_repo
from app.schemas import RecipeIn
from app.services import batch, planner
from tests.test_routes import _form

WEEK = date(2026, 6, 1)  # a Monday
HX = {"HX-Request": "true"}  # CSRF check for mutations


def _yogurt(**overrides) -> RecipeIn:
    data = {
        "title": "Jogurt s cereáliemi", "meal_type": "breakfast", "also_meal_types": ["snack"],
        "servings": 1, "prep_time_mins": 2, "cook_time_mins": 0, "protein_per_serving_g": 40,
        "calories_per_serving": 350, "main_protein": "mlecne", "tags": [], "batch_friendly": False,
        "portable": True, "instructions": "1. Smíchat.", "advance_prep": [],
        "ingredients": [{"name": "Řecký jogurt", "quantity": 300, "unit": "g", "category": "mlecne_vejce"}],
    }
    data.update(overrides)
    return RecipeIn.model_validate(data)


def _db(client):
    return client.app.state.db


def test_extras_are_cleaned():
    r = _yogurt(also_meal_types=["snack", "breakfast", "snack", "light"])
    assert r.also_meal_types == ["snack", "light"]  # no primary, no duplicates, fixed order
    assert r.meal_types == ["breakfast", "snack", "light"]


def test_repository_round_trip_and_sql_filter(client):
    with _db(client).connection() as conn:
        rid = recipes_repo.create(conn, _yogurt(), status="saved", source="manual")
        assert recipes_repo.get(conn, rid).also_meal_types == ["snack"]
        assert rid in {r.id for r in recipes_repo.list_recipes(conn, meal_type="snack")}
        assert rid in {r.id for r in recipes_repo.list_recipes(conn, meal_type="breakfast")}
        assert rid not in {r.id for r in recipes_repo.list_recipes(conn, meal_type="main")}


def test_offered_and_planned_in_snack_slots(client):
    with _db(client).connection() as conn:
        rid = recipes_repo.create(conn, _yogurt(protein_per_serving_g=60), status="saved", source="manual")
        state = planner.PlanState.load(conn, WEEK, rng=random.Random(1))
        assert rid in {c.recipe.id for c in planner.rank_candidates(state, WEEK, "snack_am")}
        assert not planner.violations(state, WEEK, "snack_am", state.recipes[rid])
        assert planner.violations(state, WEEK, "lunch", state.recipes[rid])  # not a main dish
    assert "Jogurt s cereáliemi" in client.get(f"/planner/slot/{WEEK}/snack_pm/swap").text


def test_cookbook_filter_matches_extra_types(client):
    with _db(client).connection() as conn:
        recipes_repo.create(conn, _yogurt(), status="saved", source="manual")
    html = client.get("/cookbook/list", params={"meal_type": "snack"}).text
    assert "Jogurt s cereáliemi" in html and "Snídaně, Svačina" in html


def test_editor_round_trip(client):
    resp = client.post("/cookbook/new", data=_form(meal_type="breakfast", also_meal_types=["snack", "breakfast", "x"]), headers=HX)
    rid = int(resp.headers["HX-Redirect"].rsplit("/", 1)[1])
    with _db(client).connection() as conn:
        assert recipes_repo.get(conn, rid).also_meal_types == ["snack"]
    edit = client.get(f"/cookbook/{rid}/edit").text
    assert 'name="also_meal_types" value="snack" class="sr-only" checked' in edit
    # Unticking everything clears the extras.
    client.post(f"/cookbook/{rid}/edit", data=_form(meal_type="breakfast"), headers=HX)
    with _db(client).connection() as conn:
        assert recipes_repo.get(conn, rid).also_meal_types == []


def test_light_dinner_that_is_also_a_main_can_be_a_batch(client):
    with _db(client).connection() as conn:
        rid = recipes_repo.create(
            conn, _yogurt(meal_type="light", also_meal_types=["main"], batch_friendly=True),
            status="saved", source="manual",
        )
        assert batch.can_be_source(recipes_repo.get(conn, rid))


def test_migration_006_defaults_to_no_extras(client):
    with _db(client).connection() as conn:
        seeds = recipes_repo.list_recipes(conn)
        assert seeds and all(r.also_meal_types == [] for r in seeds)
        assert all(r.meal_types == [r.meal_type] for r in seeds)


def test_generated_week_can_use_breakfast_recipe_as_snack(client):
    with _db(client).connection() as conn:
        conn.execute("DELETE FROM recipes WHERE meal_type = 'snack'")
        recipes_repo.create(conn, _yogurt(protein_per_serving_g=60), status="saved", source="manual")
        state = planner.PlanState.load(conn, WEEK, rng=random.Random(1))
        planner.persist_placements(conn, planner.generate(state, WEEK, ai_enabled=False).placed)
        snacks = [s for s in slots_repo.list_range(conn, WEEK, WEEK + timedelta(days=6)) if s.slot_type == "snack_am"]
    assert snacks, "the only snack-capable recipe should fill the snack slots"


def test_run_days_setting_saved_and_kept_when_missing(client):
    from app.repositories import settings as settings_repo
    from tests.test_preferences import _planning

    client.post("/settings/planning", data=_planning(small_meal_run_days="5"), headers=HX)
    with _db(client).connection() as conn:
        assert settings_repo.load(conn).small_meal_run_days == 5
    client.post("/settings/planning", data=_planning(), headers=HX)  # older page without the field
    with _db(client).connection() as conn:
        assert settings_repo.load(conn).small_meal_run_days == 5
    resp = client.post("/settings/planning", data=_planning(small_meal_run_days="9"), headers=HX)
    with _db(client).connection() as conn:
        assert settings_repo.load(conn).small_meal_run_days == 5  # out of range: not stored
    assert 'name="small_meal_run_days"' in resp.text
