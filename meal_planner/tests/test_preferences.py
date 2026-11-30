"""Preferences tab (SPEC §7.8) and portable breakfasts on work days."""

from __future__ import annotations

import asyncio
import json
import re
import random
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.db import init_db
from app.llm.mock import MockLLMClient
from app.llm.prompts import user_prompt
from app.main import create_app
from app.repositories import persons as persons_repo
from app.repositories import recipes as recipes_repo
from app.repositories import settings as settings_repo
from app.repositories import staples as staples_repo
from app.schemas import HouseholdSettings, RecipeRequest
from app.services import planner

HX = {"HX-Request": "true"}
WEEK = date(2026, 6, 1)  # Monday


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path)), headers=HX) as c:
        yield c


def _settings(client):
    with client.app.state.db.connection() as conn:
        return settings_repo.load(conn)


# --- Settings page ------------------------------------------------------------------------------

def test_settings_page_sections(client):
    html = client.get("/settings").text
    for heading in ("Osoby", "Vaření a chutě", "Plánování", "Oblíbené značky", "Nekupovat", "Umělá inteligence"):
        assert heading in html
    assert 'value="Osoba 1"' in html and 'value="1,2"' in html
    assert 'name="share_dinner" type="number" min="0" max="100" step="1" value="30"' in html
    # Protein per meal in grams: dinner = 270 g / 2.0 portions x 30 % x portion factor
    assert re.search(r"Večeře</td>\s*<td[^>]*>49 g</td>\s*<td[^>]*>32 g</td>", html)
    assert "Za den" in html


def test_save_persons(client):
    resp = client.post("/settings/persons", data={
        "person_1_name": "Vojta", "person_1_target": "170", "person_1_factor": "1,3",
        "person_2_name": "Jana", "person_2_target": "115", "person_2_factor": "0.8",
    })
    assert "Uloženo" in json.loads(resp.headers["HX-Trigger"])["toast"]["message"]
    with client.app.state.db.connection() as conn:
        p1, p2 = persons_repo.list_persons(conn)
    assert (p1.name, p1.daily_protein_target_g, p1.portion_factor) == ("Vojta", 170, 1.3)
    assert p2.name == "Jana"


def test_save_persons_invalid_keeps_old(client):
    resp = client.post("/settings/persons", data={
        "person_1_name": "", "person_1_target": "abc", "person_1_factor": "1",
        "person_2_name": "Jana", "person_2_target": "115", "person_2_factor": "0.8",
    })
    assert "zkontrolujte" in resp.text
    with client.app.state.db.connection() as conn:
        assert [p.name for p in persons_repo.list_persons(conn)] == ["Osoba 1", "Osoba 2"]


def _planning(**overrides):
    data = {"fridge_max_fresh_meat_per_week": "4", "no_repeat_days": "10", "new_ai_recipes_per_week": "0",
            "share_manual": "on", "share_breakfast": "20", "share_snack_am": "10", "share_lunch": "30", "share_snack_pm": "10",
            "share_dinner": "30"}
    data.update({f"warn_{c}": "5" for c in HouseholdSettings().order_warning_days})
    data.update(overrides)
    return data


def test_save_planning(client):
    client.post("/settings/planning", data=_planning())
    s = _settings(client)
    assert s.fridge_max_fresh_meat_per_week == 4 and s.no_repeat_days == 10 and s.new_ai_recipes_per_week == 0
    assert s.slot_protein_share["lunch"] == pytest.approx(0.30)
    assert set(s.order_warning_days.values()) == {5}


def test_planning_shares_must_sum_to_100(client):
    resp = client.post("/settings/planning", data=_planning(share_dinner="50"))
    assert "100 %" in resp.text
    assert _settings(client).slot_protein_share is None  # still automatic


def test_planning_rejects_out_of_range(client):
    resp = client.post("/settings/planning", data=_planning(no_repeat_days="-1"))
    assert "nic se neuložilo" in resp.text


def test_cooking_section_saves_work_days(client):
    client.post("/settings/cooking", data={
        "cooking_days": ["6"], "work_days": ["0", "1", "2"], "quick_meal_max_mins": "20",
        "batch_max_leftovers": "2", "leftover_max_days": "3", "food_style": "x",
    })
    s = _settings(client)
    assert s.work_days == [0, 1, 2] and s.portable_breakfast_on_work_days is False  # unchecked box


def test_brands_crud(client):
    client.post("/settings/brands", data={"ingredient_name": " Vejce ", "preferred_product": "Z volného chovu"})
    html = client.post("/settings/brands", data={"ingredient_name": "vejce", "preferred_product": "Bio vejce",
                                                 "note": "10 ks"}).text
    assert "Bio vejce" in html and "Z volného chovu" not in html
    with client.app.state.db.connection() as conn:
        (brand,) = staples_repo.list_brands(conn)
    assert "Vyplňte" in client.post("/settings/brands", data={"ingredient_name": "x"}).text
    client.post(f"/settings/brands/{brand.id}/delete")
    with client.app.state.db.connection() as conn:
        assert staples_repo.list_brands(conn) == []


def test_staples_add_and_remove(client):
    html = client.post("/settings/staples", data={"name": "Bobkový list, ocet"}).text
    assert "bobkový list" in html and "ocet" in html
    html = client.post("/settings/staples/delete", data={"name": "ocet"}).text
    assert ">\n      ocet" not in html
    with client.app.state.db.connection() as conn:
        assert "ocet" not in staples_repo.list_staples(conn)


# --- Portable breakfasts ----------------------------------------------------------------------------

@pytest.fixture
def conn(tmp_path):
    database = init_db(tmp_path / "test.db")
    with database.connection() as c:
        yield c


def test_seeded_portable_flags(conn):
    portable = {r.title for r in recipes_repo.list_recipes(conn, meal_type="breakfast") if r.portable}
    assert portable == {"Tvarohová miska s borůvkami a ořechy", "Overnight oats se skyrem a jahodami",
                        "Celozrnný sendvič s vejcem a sýrem"}


def test_work_day_breakfast_must_be_portable(conn):
    state = planner.PlanState.load(conn, WEEK)
    eggs = next(r for r in state.candidates["breakfast"] if r.title.startswith("Míchaná"))
    saturday = WEEK + timedelta(days=5)
    assert "Nedá se vzít s sebou do práce." in planner.violations(state, WEEK, "breakfast", eggs)
    assert not planner.violations(state, saturday, "breakfast", eggs)


def test_portable_rule_can_be_switched_off(conn):
    settings_repo.save(conn, HouseholdSettings(portable_breakfast_on_work_days=False))
    state = planner.PlanState.load(conn, WEEK)
    eggs = next(r for r in state.candidates["breakfast"] if r.title.startswith("Míchaná"))
    assert not planner.violations(state, WEEK, "breakfast", eggs)


def test_generated_week_has_portable_workday_breakfasts(conn):
    state = planner.PlanState.load(conn, WEEK, rng=random.Random(5))
    planner.generate(state, WEEK, ai_enabled=False)
    for offset in range(5):
        assert state.recipe_at(WEEK + timedelta(days=offset), "breakfast").portable


def test_ai_asked_for_portable_breakfast_on_work_days(conn):
    state = planner.PlanState.load(conn, WEEK)
    assert planner.build_ai_request(state, WEEK, "breakfast").portable
    assert not planner.build_ai_request(state, WEEK + timedelta(days=5), "breakfast").portable
    assert not planner.build_ai_request(state, WEEK, "lunch").portable
    assert "s sebou" in user_prompt(RecipeRequest(meal_type="breakfast", protein_target_g=30, portable=True))


def test_llm_retries_non_portable_draft():
    def draft(portable):
        return json.dumps({
            "title": "Snídaně", "meal_type": "breakfast", "servings": 2, "prep_time_mins": 5, "cook_time_mins": 0,
            "protein_per_serving_g": 35, "calories_per_serving": 400, "main_protein": "mlecne", "tags": [],
            "batch_friendly": False, "portable": portable, "instructions": "", "advance_prep": [],
            "ingredients": [{"name": "Tvaroh", "quantity": 250, "unit": "g", "category": "mlecne_vejce"}],
        })

    client = MockLLMClient(responses=[draft(False), draft(True)])
    result = asyncio.run(client.generate_recipe(
        RecipeRequest(meal_type="breakfast", protein_target_g=30, portable=True)))
    assert result.portable and len(client.calls) == 2


def test_editor_saves_portable(client):
    from tests.test_routes import _form

    resp = client.post("/cookbook/new", data=_form(meal_type="breakfast", portable="on"))
    rid = int(resp.headers["HX-Redirect"].rsplit("/", 1)[1])
    with client.app.state.db.connection() as conn:
        assert recipes_repo.get(conn, rid).portable is True
    assert "S sebou" in client.get(f"/cookbook/{rid}").text
