"""Migrations, first-boot seeding and the seed cookbook's content rules (SPEC §6, §7.2)."""

from __future__ import annotations

import sqlite3

import pytest

from app import db as db_module
from app.db import init_db, load_seed_recipes, migrate
from app.repositories import persons as persons_repo
from app.repositories import settings as settings_repo
from app.repositories import staples as staples_repo
from app.schemas import HouseholdSettings, SLOT_MEAL_TYPE
from app.services.nutrition import slot_reference_target

SEED_STAPLES = {"sůl", "pepř", "olivový olej", "olej", "voda", "cukr", "mletá paprika", "česnek sušený"}


@pytest.fixture
def database(tmp_path):
    return init_db(tmp_path / "test.db")


def _counts(conn):
    return {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("recipes", "recipe_ingredients", "persons", "skip_staples")
    }


def test_fresh_db_is_seeded(database):
    with database.connection() as conn:
        counts = _counts(conn)
        assert counts["recipes"] == 21
        assert counts["persons"] == 2
        assert counts["recipe_ingredients"] > 14
        assert set(staples_repo.list_staples(conn)) == SEED_STAPLES
        persons = persons_repo.list_persons(conn)
        assert [(p.name, p.daily_protein_target_g, p.portion_factor) for p in persons] == [
            ("Osoba 1", 160, 1.2),
            ("Osoba 2", 110, 0.8),
        ]
        assert db_module.current_version(conn) == len(db_module._migrations())
        statuses = {r[0] for r in conn.execute("SELECT DISTINCT status || '/' || source FROM recipes")}
        assert statuses == {"saved/seed"}


def test_rerun_does_not_duplicate(tmp_path):
    path = tmp_path / "test.db"
    init_db(path)
    with sqlite3.connect(path) as conn:
        before = _counts(conn)
    init_db(path)
    init_db(path)
    with sqlite3.connect(path) as conn:
        assert _counts(conn) == before
        assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == len(db_module._migrations())


def test_no_seed_when_recipes_exist(tmp_path):
    path = tmp_path / "test.db"
    database = init_db(path)
    with database.connection() as conn:
        conn.execute("DELETE FROM recipes WHERE id > 1")
    init_db(path)
    with database.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM recipes").fetchone()[0] == 1


def test_wal_and_foreign_keys(database):
    with database.connection() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        recipe_id = conn.execute("SELECT id FROM recipes LIMIT 1").fetchone()[0]
        conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))
        left = conn.execute(
            "SELECT COUNT(*) FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,)
        ).fetchone()[0]
        assert left == 0


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "001_ok.sql").write_text("CREATE TABLE a (x INTEGER);", encoding="utf-8")
    (migrations / "002_bad.sql").write_text(
        "CREATE TABLE b (x INTEGER);\nINSERT INTO nope VALUES (1);", encoding="utf-8"
    )
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", migrations)
    conn = sqlite3.connect(tmp_path / "m.db")
    with pytest.raises(sqlite3.Error):
        migrate(conn)
    assert db_module.current_version(conn) == 1
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "a" in tables and "b" not in tables
    conn.close()


def test_migration_numbering_must_be_contiguous(tmp_path, monkeypatch):
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "001_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (migrations / "003_c.sql").write_text("SELECT 1;", encoding="utf-8")
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", migrations)
    with pytest.raises(RuntimeError):
        migrate(sqlite3.connect(":memory:"))


# --- Seed content rules -------------------------------------------------------------

SEEDS = load_seed_recipes()


def test_seed_counts_per_meal_type():
    by_type = {t: [r for r in SEEDS if r.meal_type == t] for t in ("breakfast", "snack", "main", "light")}
    assert [len(by_type[t]) for t in ("breakfast", "snack", "main", "light")] == [5, 3, 8, 5]
    assert not any(r.is_fresh_meat_fish for r in by_type["light"])  # no cooking, no fridge budget
    assert sum(r.portable for r in by_type["breakfast"]) >= 3


def test_seed_mains_rules():
    mains = [r for r in SEEDS if r.meal_type == "main"]
    assert all(r.protein_per_serving_g >= 40 for r in mains)
    assert sum(r.batch_friendly for r in mains) >= 5
    assert all(r.servings == 4 for r in mains if r.batch_friendly)
    quick_limit = HouseholdSettings().quick_meal_max_mins
    assert sum(r.total_time_mins <= quick_limit for r in mains) >= 2
    assert sum(r.is_fresh_meat_fish for r in mains) >= 3
    assert sum(not r.is_fresh_meat_fish for r in mains) >= 3
    assert len({r.main_protein for r in mains}) >= 6


def test_seed_titles_unique_and_advance_prep_present():
    titles = [r.title.lower() for r in SEEDS]
    assert len(titles) == len(set(titles))
    actions = " ".join(p.action.lower() for r in SEEDS for p in r.advance_prep)
    assert "namočit" in actions  # soaking legumes


def test_batch_friendly_only_for_mains():
    assert all(r.meal_type == "main" for r in SEEDS if r.batch_friendly)


def test_seeds_meet_default_slot_protein_rule():
    """Every seed must pass the generator's hard rule (>= 0.85 x slot reference)
    for each slot it fits, with the default persons and shares."""
    from app.schemas import Person

    persons = [
        Person(id=1, name="Osoba 1", daily_protein_target_g=160, portion_factor=1.2),
        Person(id=2, name="Osoba 2", daily_protein_target_g=110, portion_factor=0.8),
    ]
    for style in ("main", "light"):
        household = HouseholdSettings(dinner_style=style)
        shares = household.effective_slot_protein_share
        for slot_type in SLOT_MEAL_TYPE:
            meal_type = household.meal_type_for(slot_type)
            need = 0.85 * slot_reference_target(persons, shares, slot_type)
            for recipe in (r for r in SEEDS if r.meal_type == meal_type):
                assert recipe.protein_per_serving_g >= need, (style, slot_type, recipe.title)


def test_settings_defaults_when_empty(database):
    with database.connection() as conn:
        assert settings_repo.load(conn) == HouseholdSettings()
