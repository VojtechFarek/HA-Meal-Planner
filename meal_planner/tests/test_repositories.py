from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.db import init_db
from app.repositories import persons as persons_repo
from app.repositories import recipes as recipes_repo
from app.repositories import settings as settings_repo
from app.repositories import staples as staples_repo
from app.schemas import HouseholdSettings, Person, RecipeIn


@pytest.fixture
def conn(tmp_path):
    database = init_db(tmp_path / "test.db")
    with database.connection() as c:
        yield c


def _recipe(**overrides) -> RecipeIn:
    data = {
        "title": "  Testovací   recept ",
        "meal_type": "main",
        "servings": 2,
        "prep_time_mins": 5,
        "cook_time_mins": 10,
        "protein_per_serving_g": 45,
        "calories_per_serving": 600,
        "main_protein": "kure",
        "tags": ["Rychlé", "rychlé ", "do krabičky"],
        "batch_friendly": True,
        "instructions": "1. Krok\n2. Krok",
        "advance_prep": [{"action": "Rozmrazit kuřecí prsa", "hours_before": 12}],
        "ingredients": [
            {"name": "Kuřecí prsa", "quantity": 400, "unit": "g", "category": "maso_ryby"},
            {"name": "Rýže", "quantity": 150, "unit": "g", "category": "trvanlive"},
        ],
        "rating": 4,
        "is_favorite": True,
    }
    data.update(overrides)
    return RecipeIn.model_validate(data)


def test_recipe_roundtrip(conn):
    recipe_id = recipes_repo.create(conn, _recipe(), status="draft", source="manual")
    got = recipes_repo.get(conn, recipe_id)
    assert got.title == "Testovací   recept"  # stripped, inner spaces kept
    assert got.tags == ["rychlé", "do krabičky"]
    assert [i.name for i in got.ingredients] == ["Kuřecí prsa", "Rýže"]
    assert got.advance_prep[0].hours_before == 12
    assert got.is_fresh_meat_fish and got.total_time_mins == 15
    assert got.status == "draft" and got.source == "manual"
    assert got.rating == 4 and got.is_favorite is True and got.batch_friendly is True


def test_recipe_update_replaces_ingredients_in_order(conn):
    recipe_id = recipes_repo.create(conn, _recipe(), status="saved", source="manual")
    updated = _recipe(
        ingredients=[
            {"name": "Tofu", "quantity": 400, "unit": "g", "category": "mlecne_vejce"},
            {"name": "Vejce", "quantity": 2, "unit": "ks", "category": "mlecne_vejce"},
            {"name": "Rýže", "quantity": 100, "unit": "g", "category": "trvanlive"},
        ],
        rating=None,
    )
    recipes_repo.update(conn, recipe_id, updated)
    got = recipes_repo.get(conn, recipe_id)
    assert [i.name for i in got.ingredients] == ["Tofu", "Vejce", "Rýže"]
    assert got.rating is None and not got.is_fresh_meat_fish


def test_update_missing_recipe_raises(conn):
    with pytest.raises(LookupError):
        recipes_repo.update(conn, 9999, _recipe())


def test_list_filters(conn):
    recipes_repo.create(conn, _recipe(title="Draft"), status="draft", source="ai")
    saved_mains = recipes_repo.list_recipes(conn, meal_type="main", status="saved")
    assert len(saved_mains) == 8
    assert all(r.status == "saved" for r in saved_mains)
    drafts = recipes_repo.list_recipes(conn, status="draft")
    assert [r.title for r in drafts] == ["Draft"]


def test_invalid_recipe_rejected():
    with pytest.raises(ValidationError):
        _recipe(ingredients=[{"name": "Mouka", "quantity": 1, "unit": "kg", "category": "trvanlive"}])
    with pytest.raises(ValidationError):
        _recipe(rating=6)
    with pytest.raises(ValidationError):
        _recipe(ingredients=[])


def test_delete_stale_drafts(conn):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    old = (now - timedelta(days=15)).isoformat(timespec="seconds")
    fresh = (now - timedelta(days=2)).isoformat(timespec="seconds")
    old_unused = recipes_repo.create(conn, _recipe(title="Old"), status="draft", source="ai", now=old)
    old_used = recipes_repo.create(conn, _recipe(title="Old used"), status="draft", source="ai", now=old)
    fresh_draft = recipes_repo.create(conn, _recipe(title="Fresh"), status="draft", source="ai", now=fresh)
    old_saved = recipes_repo.create(conn, _recipe(title="Old saved"), status="saved", source="ai", now=old)
    conn.execute(
        "INSERT INTO meal_slots (date, slot_type, recipe_id) VALUES ('2026-06-02', 'lunch', ?)", (old_used,)
    )
    assert recipes_repo.delete_stale_drafts(conn, now=now) == 1
    assert recipes_repo.get(conn, old_unused) is None
    for kept in (old_used, fresh_draft, old_saved):
        assert recipes_repo.get(conn, kept) is not None


def test_deleting_recipe_clears_slot(conn):
    recipe_id = recipes_repo.create(conn, _recipe(), status="saved", source="manual")
    conn.execute("INSERT INTO meal_slots (date, slot_type, recipe_id) VALUES ('2026-06-02', 'lunch', ?)", (recipe_id,))
    recipes_repo.delete(conn, recipe_id)
    assert conn.execute("SELECT recipe_id FROM meal_slots").fetchone()[0] is None


# --- Persons ----------------------------------------------------------------------

def test_update_person(conn):
    persons_repo.update_person(conn, Person(id=2, name="Jana", daily_protein_target_g=120, portion_factor=0.9))
    assert persons_repo.list_persons(conn)[1].name == "Jana"
    with pytest.raises(LookupError):
        persons_repo.update_person(conn, Person(id=3, name="X", daily_protein_target_g=1, portion_factor=1))


# --- Settings ---------------------------------------------------------------------

def test_settings_roundtrip(conn):
    s = HouseholdSettings(fridge_max_fresh_meat_per_week=4, no_repeat_days=5)
    settings_repo.save(conn, s)
    assert settings_repo.load(conn) == s


def test_settings_invalid_stored_value_falls_back_per_key(conn):
    conn.execute("INSERT INTO settings VALUES ('leftover_max_days', '2')")
    conn.execute("INSERT INTO settings VALUES ('no_repeat_days', '-5')")
    conn.execute("INSERT INTO settings VALUES ('slot_protein_share', ?)", (json.dumps({"breakfast": 1}),))
    conn.execute("INSERT INTO settings VALUES ('unknown', '1')")
    loaded = settings_repo.load(conn)
    assert loaded.leftover_max_days == 2
    assert loaded.no_repeat_days == 7
    assert loaded.slot_protein_share == HouseholdSettings().slot_protein_share


@pytest.mark.parametrize(
    "bad",
    [
        {"slot_protein_share": {"breakfast": 0.5, "snack_am": 0.1, "lunch": 0.25, "snack_pm": 0.1, "dinner": 0.3}},
        {"slot_protein_share": {"breakfast": 1.0}},
        {"order_warning_days": {"maso_ryby": 3}},
        {"fridge_max_fresh_meat_per_week": -1},
        {"leftover_max_days": 0},
    ],
)
def test_settings_validation(bad):
    with pytest.raises(ValidationError):
        HouseholdSettings(**bad)


# --- Staples & brands ---------------------------------------------------------------

def test_staples_normalized(conn):
    assert staples_repo.add_staple(conn, "  Bobkový   LIST ") == "bobkový list"
    staples_repo.add_staple(conn, "bobkový list")
    assert staples_repo.list_staples(conn).count("bobkový list") == 1
    staples_repo.remove_staple(conn, "BOBKOVÝ LIST")
    assert "bobkový list" not in staples_repo.list_staples(conn)


def test_brand_upsert(conn):
    first = staples_repo.upsert_brand(conn, "Kuřecí  prsa", "Vodňanské kuře")
    second = staples_repo.upsert_brand(conn, "kuřecí prsa", "Vodňanské kuře chlazené", "jen chlazené")
    assert first == second
    assert staples_repo.brand_map(conn) == {"kuřecí prsa": "Vodňanské kuře chlazené"}
    staples_repo.delete_brand(conn, first)
    assert staples_repo.list_brands(conn) == []
