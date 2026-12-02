"""Rating, favourites and "Nechceme" from the planner and the recipe page."""

from __future__ import annotations

import json
import random
import shutil
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import db as db_module
from app.config import Config
from app.db import init_db, migrate
from app.main import create_app
from app.repositories import recipes as recipes_repo
from app.repositories import slots as slots_repo
from app.services import planner

HX = {"HX-Request": "true"}
WEEK = "2026-06-08"  # Monday


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path)), headers=HX) as c:
        yield c


def _recipe(c, fragment):
    with c.app.state.db.connection() as conn:
        return next(r for r in recipes_repo.list_recipes(conn) if fragment in r.title)


def _get(c, recipe_id):
    with c.app.state.db.connection() as conn:
        return recipes_repo.get(conn, recipe_id)


def _plan(c, slot_type, recipe_id, day=WEEK):
    c.post(f"/planner/slot/{day}/{slot_type}/set", data={"recipe_id": recipe_id})


# --- From the planner --------------------------------------------------------------------------

def test_rate_from_planner(client):
    chilli = _recipe(client, "chilli")
    _plan(client, "lunch", chilli.id)
    resp = client.post(f"/planner/slot/{WEEK}/lunch/rate", data={"rating": 2})
    assert 'id="week"' in resp.text
    assert "2/5" in json.loads(resp.headers["HX-Trigger"])["toast"]["message"]
    assert _get(client, chilli.id).rating == 2
    assert client.post(f"/planner/slot/{WEEK}/lunch/rate", data={"rating": 7}).status_code == 422


def test_favorite_toggle_from_planner(client):
    chilli = _recipe(client, "chilli")
    _plan(client, "lunch", chilli.id)
    client.post(f"/planner/slot/{WEEK}/lunch/favorite")
    assert _get(client, chilli.id).is_favorite
    client.post(f"/planner/slot/{WEEK}/lunch/favorite")
    assert not _get(client, chilli.id).is_favorite


def test_hide_from_planner_clears_slot_and_leftovers(client):
    chilli = _recipe(client, "chilli")
    _plan(client, "lunch", chilli.id)
    with client.app.state.db.connection() as conn:
        source = slots_repo.get(conn, date(2026, 6, 8), "lunch")
    client.post("/planner/slot/2026-06-09/lunch/leftover", data={"source_slot_id": source.id})
    sheet = client.get(f"/planner/slot/{WEEK}/lunch").text
    assert "Nechceme: „Hovězí chilli con carne“ se už nebude plánovat a toto jídlo i jeho zbytky se vyprázdní" in sheet

    resp = client.post(f"/planner/slot/{WEEK}/lunch/hide")
    assert "Kuchařce" in json.loads(resp.headers["HX-Trigger"])["toast"]["message"]
    assert _get(client, chilli.id).hidden
    with client.app.state.db.connection() as conn:
        assert slots_repo.list_range(conn, date(2026, 6, 8), date(2026, 6, 14)) == []


def test_actions_on_empty_slot_404(client):
    for action in ("rate", "favorite", "hide"):
        data = {"rating": 3} if action == "rate" else {}
        assert client.post(f"/planner/slot/{WEEK}/dinner/{action}", data=data).status_code == 404


def test_sheet_shows_feedback_only_for_planned_meals(client):
    _plan(client, "lunch", _recipe(client, "chilli").id)
    planned = client.get(f"/planner/slot/{WEEK}/lunch").text
    assert "Jak vám chutnalo?" in planned and ">Nechceme</button>" in planned
    assert "Otevřít recept" in planned
    empty = client.get(f"/planner/slot/{WEEK}/dinner").text
    assert "Jak vám chutnalo?" not in empty and "Nechceme" not in empty
    assert "Vybrat z kuchařky" in empty


# --- Generator & swap window ---------------------------------------------------------------------

def test_hidden_recipe_never_offered_or_generated(client):
    chilli = _recipe(client, "chilli")
    client.post(f"/cookbook/{chilli.id}/hidden", data={"hidden": "1"})
    assert "chilli" not in client.get(f"/planner/slot/{WEEK}/lunch/swap").text
    client.post("/planner/generate", data={"week": WEEK})
    with client.app.state.db.connection() as conn:
        used = {s.recipe_id for s in slots_repo.list_range(conn, date(2026, 6, 8), date(2026, 6, 14))}
    assert chilli.id not in used


def test_low_rating_is_penalised(tmp_path):
    database = init_db(tmp_path / "t.db")
    with database.connection() as conn:
        chilli = next(r for r in recipes_repo.list_recipes(conn) if "chilli" in r.title)
        state = planner.PlanState.load(conn, date(2026, 6, 8), rng=random.Random(1))
        before = planner.score(state, date(2026, 6, 10), "lunch", state.recipes[chilli.id])
        recipes_repo.set_rating(conn, chilli.id, 1)
        state = planner.PlanState.load(conn, date(2026, 6, 8))
        after = planner.score(state, date(2026, 6, 10), "lunch", state.recipes[chilli.id])
    assert after == pytest.approx(before - planner.PENALTY_BAD_RATING)


# --- Recipe page & cookbook ----------------------------------------------------------------------

def test_recipe_page_feedback(client):
    rid = _recipe(client, "chilli").id
    assert client.post(f"/cookbook/{rid}/rate", data={"rating": "5"}).headers["HX-Redirect"] == f"/cookbook/{rid}"
    assert _get(client, rid).rating == 5
    client.post(f"/cookbook/{rid}/rate", data={"rating": "0"})
    assert _get(client, rid).rating is None
    assert client.post(f"/cookbook/{rid}/rate", data={"rating": "9"}).status_code == 422
    client.post(f"/cookbook/{rid}/favorite")
    assert _get(client, rid).is_favorite

    client.post(f"/cookbook/{rid}/hidden", data={"hidden": "1"})
    page = client.get(f"/cookbook/{rid}").text
    assert "„Nechceme“" in page and "Zase plánovat" in page
    client.post(f"/cookbook/{rid}/hidden", data={"hidden": "0"})
    assert not _get(client, rid).hidden


def test_hidden_filter_and_badge(client):
    rid = _recipe(client, "chilli").id
    client.post(f"/cookbook/{rid}/hidden", data={"hidden": "1"})
    html = client.get("/cookbook/list", params={"status": "hidden"}).text
    assert "1 recept" in html and "Hovězí chilli con carne" in html and ">Nechceme</span>" in html


def test_editing_keeps_hidden_flag(client):
    from tests.test_routes import _form

    rid = _recipe(client, "chilli").id
    client.post(f"/cookbook/{rid}/hidden", data={"hidden": "1"})
    client.post(f"/cookbook/{rid}/edit", data=_form(title="Chilli upravené"))
    recipe = _get(client, rid)
    assert recipe.title == "Chilli upravené" and recipe.hidden


# --- Migration 004 on an existing database --------------------------------------------------------

def test_migration_004_keeps_data(tmp_path, monkeypatch):
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    for name in ("001_init.sql", "002_portable.sql", "003_light_dinner.sql"):
        shutil.copy(db_module.MIGRATIONS_DIR / name, old_dir / name)
    real_dir = db_module.MIGRATIONS_DIR
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", old_dir)
    path = tmp_path / "v3.db"
    conn = sqlite3.connect(path)
    migrate(conn)
    conn.execute("INSERT INTO recipes (id, title, meal_type, servings, status, source, created_at, updated_at, rating) "
                 "VALUES (3, 'Starý', 'main', 2, 'saved', 'manual', 'x', 'x', 4)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", real_dir)

    database = init_db(path)
    with database.connection() as c:
        recipe = recipes_repo.get(c, 3)
    assert recipe.title == "Starý" and recipe.rating == 4 and recipe.hidden is False
