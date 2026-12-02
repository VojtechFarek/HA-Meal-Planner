"""Light (cold) dinners, automatic protein split, and upgrading an existing database."""

from __future__ import annotations

import random
import shutil
import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import db as db_module
from app.config import Config
from app.db import init_db, migrate
from app.main import create_app
from app.repositories import recipes as recipes_repo
from app.repositories import settings as settings_repo
from app.repositories import slots as slots_repo
from app.schemas import LIGHT_DINNER_SLOT_PROTEIN_SHARE, HouseholdSettings
from app.services import batch, planner

WEEK = date(2026, 6, 8)  # Monday


@pytest.fixture
def conn(tmp_path):
    database = init_db(tmp_path / "test.db")
    with database.connection() as c:
        settings_repo.save(c, HouseholdSettings(dinner_style="light"))
        yield c


def _generate(conn, week=WEEK, ai=False, seed=1):
    state = planner.PlanState.load(conn, week, rng=random.Random(seed))
    result = planner.generate(state, week, ai_enabled=ai)
    planner.persist_placements(conn, result.placed)
    return result


# --- Settings model ---------------------------------------------------------------------------

def test_automatic_protein_split_follows_dinner_style():
    assert HouseholdSettings().effective_slot_protein_share["dinner"] == pytest.approx(0.30)
    light = HouseholdSettings(dinner_style="light")
    assert light.effective_slot_protein_share == LIGHT_DINNER_SLOT_PROTEIN_SHARE
    manual = {"breakfast": 0.2, "snack_am": 0.1, "lunch": 0.4, "snack_pm": 0.1, "dinner": 0.2}
    assert HouseholdSettings(dinner_style="light", slot_protein_share=manual).effective_slot_protein_share == manual
    assert light.main_slots == ("lunch",) and HouseholdSettings().main_slots == ("lunch", "dinner")
    assert light.meal_type_for("dinner") == "light" and light.meal_type_for("lunch") == "main"


# --- Planner -----------------------------------------------------------------------------------

def test_generated_week_with_light_dinners(conn):
    _generate(conn, WEEK - timedelta(days=7))  # a week before, so batches exist
    result = _generate(conn)
    state = planner.PlanState.load(conn, WEEK)
    for day in planner.week_dates(WEEK):
        dinner = state.slots[(day, "dinner")]
        assert state.recipes[dinner.recipe_id].meal_type == "light"
        assert not dinner.is_leftover
        lunch = state.slots.get((day, "lunch"))
        if lunch:
            assert state.recipes[lunch.recipe_id].meal_type == "main"
    leftovers = [s for s in state.slots.values() if s.is_leftover and WEEK <= s.date]
    assert leftovers and all(s.slot_type == "lunch" for s in leftovers)
    assert not [u for u in result.unfilled if u[1] == "dinner"]


def test_main_dish_not_allowed_at_light_dinner(conn):
    state = planner.PlanState.load(conn, WEEK)
    chilli = next(r for r in state.candidates["main"] if "chilli" in r.title)
    assert "Nehodí se do tohoto políčka." in planner.violations(state, WEEK, "dinner", chilli)
    assert [c.recipe.meal_type for c in planner.rank_candidates(state, WEEK, "dinner")] == ["light"] * 5


def test_light_dinner_protein_target(conn):
    state = planner.PlanState.load(conn, WEEK)
    # (160 + 110) / 2.0 x 20 % = 27 g per serving; lunch 35 % = 47.25 g
    assert state.reference_target("dinner") == pytest.approx(27)
    assert state.reference_target("lunch") == pytest.approx(47.25)


def test_no_leftovers_at_light_dinner(conn):
    chilli = next(r for r in recipes_repo.list_recipes(conn, meal_type="main") if "chilli" in r.title)
    source = slots_repo.upsert(conn, WEEK, "lunch", chilli.id)
    with pytest.raises(ValueError, match="jen na oběd"):
        batch.link_leftover(conn, source, WEEK, "dinner", 3, ("lunch",))
    assert batch.eligible_sources(conn, WEEK + timedelta(days=1), "dinner", 3, ("lunch",)) == []
    assert batch.eligible_sources(conn, WEEK + timedelta(days=1), "lunch", 3, ("lunch",))


def test_ai_request_for_light_dinner(conn):
    state = planner.PlanState.load(conn, WEEK)
    req = planner.build_ai_request(state, WEEK + timedelta(days=2), "dinner")  # Wednesday: cooking day
    assert req.meal_type == "light" and not req.batch_friendly
    assert req.protein_target_g == pytest.approx(27)


def test_ai_quota_only_on_lunches(conn):
    result = _generate(conn, ai=True)
    assert result.ai_queue and all(st == "lunch" for _d, st in result.ai_queue)


# --- HTTP ----------------------------------------------------------------------------------------

HX = {"HX-Request": "true"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path)), headers=HX) as c:
        yield c


def _cooking_form(**overrides):
    data = {"cooking_days": ["2", "5", "6"], "work_days": ["0", "1", "2", "3", "4"],
            "portable_breakfast_on_work_days": "on", "quick_meal_max_mins": "20",
            "batch_max_leftovers": "2", "leftover_max_days": "3", "food_style": "x", "dinner_style": "light"}
    data.update(overrides)
    return data


def test_switch_to_light_dinners_in_settings(client):
    html = client.post("/settings/cooking", data=_cooking_form()).text
    assert 'value="light" class="mt-1" checked' in html
    with client.app.state.db.connection() as conn:
        assert settings_repo.load(conn).dinner_style == "light"
    page = client.get("/settings").text
    # Dinner now 20 %: 27 g x 1.2 = 32 g for Osoba 1; lunch 47.25 x 1.2 = 57 g
    assert "Rozdělení se nastavuje samo" in page
    assert ">32 g<" in page and ">57 g<" in page


def test_planner_hides_leftover_action_for_light_dinner(client):
    client.post("/settings/cooking", data=_cooking_form())
    assert "Zbytky z dřívějška" in client.get(f"/planner/slot/{WEEK.isoformat()}/lunch").text
    assert "Zbytky z dřívějška" not in client.get(f"/planner/slot/{WEEK.isoformat()}/dinner").text
    swap = client.get(f"/planner/slot/{WEEK.isoformat()}/dinner/swap").text
    assert "Vajíčka natvrdo na chlebu s cottage" in swap and "chilli" not in swap


def test_cookbook_filter_and_editor_know_light(client):
    assert "5 receptů" in client.get("/cookbook/list", params={"meal_type": "light"}).text
    assert '<option value="light"' in client.get("/cookbook/new").text


# --- Upgrading an existing (version 2) database --------------------------------------------------------

def _v2_database(tmp_path, monkeypatch):
    """A database as created by add-on 0.1.1: migrations 001-002, original seed types, data."""
    old_dir = tmp_path / "old_migrations"
    old_dir.mkdir()
    for name in ("001_init.sql", "002_portable.sql"):
        shutil.copy(db_module.MIGRATIONS_DIR / name, old_dir / name)
    real_dir = db_module.MIGRATIONS_DIR
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", old_dir)
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn)
    conn.execute(
        "INSERT INTO recipes (id, title, meal_type, servings, status, source, created_at, updated_at, portable) "
        "VALUES (7, 'Moje guláš', 'main', 4, 'saved', 'manual', '2026-01-01', '2026-01-01', 0)"
    )
    conn.execute("INSERT INTO recipe_ingredients (recipe_id, position, name, quantity, unit, category) "
                 "VALUES (7, 0, 'Hovězí', 500, 'g', 'maso_ryby')")
    conn.execute("INSERT INTO meal_slots (id, date, slot_type, recipe_id) VALUES (1, '2026-06-08', 'lunch', 7)")
    conn.execute("INSERT INTO meal_slots (date, slot_type, recipe_id, batch_source_slot_id) "
                 "VALUES ('2026-06-09', 'lunch', 7, 1)")
    conn.execute("INSERT INTO settings VALUES ('slot_protein_share', ?)",
                 ('{"breakfast": 0.25, "snack_am": 0.1, "lunch": 0.25, "snack_pm": 0.1, "dinner": 0.3}',))
    conn.commit()
    conn.close()
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", real_dir)
    return path


def test_upgrade_keeps_recipes_ingredients_and_plan(tmp_path, monkeypatch):
    path = _v2_database(tmp_path, monkeypatch)
    database = init_db(path)
    with database.connection() as conn:
        assert db_module.current_version(conn) == len(db_module._migrations())
        recipe = recipes_repo.get(conn, 7)
        assert recipe.title == "Moje guláš" and [i.name for i in recipe.ingredients] == ["Hovězí"]
        slots = slots_repo.list_range(conn, date(2026, 6, 8), date(2026, 6, 9))
        assert [(s.recipe_id, s.batch_source_slot_id) for s in slots] == [(7, None), (7, 1)]
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        # Light dinners were added to the existing cookbook (other seed types were not re-added).
        light = recipes_repo.list_recipes(conn, meal_type="light")
        assert len(light) == 5
        assert recipes_repo.list_recipes(conn, meal_type="breakfast") == []
        # The stored old default split is gone, so it is automatic now.
        assert settings_repo.load(conn).slot_protein_share is None
        # And the new type can be stored.
        conn.execute("UPDATE recipes SET meal_type = 'light' WHERE id = 7")


def test_upgrade_keeps_custom_split(tmp_path, monkeypatch):
    path = _v2_database(tmp_path, monkeypatch)
    custom = '{"breakfast": 0.3, "snack_am": 0.1, "lunch": 0.3, "snack_pm": 0.1, "dinner": 0.2}'
    with sqlite3.connect(path) as raw:
        raw.execute("UPDATE settings SET value_json = ? WHERE key = 'slot_protein_share'", (custom,))
    database = init_db(path)
    with database.connection() as conn:
        assert settings_repo.load(conn).slot_protein_share["breakfast"] == pytest.approx(0.3)


def test_light_seeds_not_readded_after_deleting(tmp_path):
    path = tmp_path / "t.db"
    database = init_db(path)
    with database.connection() as conn:
        conn.execute("DELETE FROM recipes WHERE meal_type = 'light'")
    init_db(path)
    with database.connection() as conn:
        assert recipes_repo.list_recipes(conn, meal_type="light") == []
