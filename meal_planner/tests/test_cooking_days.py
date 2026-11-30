"""Cooking days, quick meals, automatic leftovers, food preferences and photos."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.db import init_db
from app.llm.mock import MockLLMClient
from app.llm.prompts import user_prompt
from app.main import create_app
from app.repositories import recipes as recipes_repo
from app.repositories import settings as settings_repo
from app.repositories import slots as slots_repo
from app.schemas import HouseholdSettings, RecipeIn, RecipeRequest
from app.services import planner

WEEK = date(2026, 6, 1)  # Monday


@pytest.fixture
def conn(tmp_path):
    database = init_db(tmp_path / "test.db")
    with database.connection() as c:
        c.execute("DELETE FROM recipes WHERE meal_type = 'main'")
        yield c


def _main(title, *, minutes=15, batch_friendly=False, ingredient="Rýže", main_protein="jine"):
    return RecipeIn.model_validate({
        "title": title, "meal_type": "main", "servings": 4 if batch_friendly else 2,
        "prep_time_mins": minutes, "cook_time_mins": 0, "protein_per_serving_g": 45,
        "calories_per_serving": 600, "main_protein": main_protein, "tags": [],
        "batch_friendly": batch_friendly, "instructions": "", "advance_prep": [],
        "ingredients": [{"name": ingredient, "quantity": 100, "unit": "g", "category": "trvanlive"}],
    })


def _add(conn, *recipes):
    return [recipes_repo.create(conn, r, status="saved", source="manual") for r in recipes]


def _settings(conn, **kw):
    settings_repo.save(conn, HouseholdSettings(**kw))


def _generate(conn, week=WEEK, ai=False):
    state = planner.PlanState.load(conn, week, rng=random.Random(3))
    result = planner.generate(state, week, ai_enabled=ai)
    planner.persist_placements(conn, result.placed)
    return result


def _main_slots(conn):
    return {
        (s.date, s.slot_type): s
        for s in slots_repo.list_range(conn, WEEK, WEEK + timedelta(days=6))
        if s.slot_type in ("lunch", "dinner")
    }


def test_batch_on_cooking_day_feeds_following_days(conn):
    batch_id, quick_id = _add(conn, _main("Guláš", minutes=60, batch_friendly=True), _main("Rychlovka", minutes=10))
    _settings(conn, cooking_days=[0], batch_max_leftovers=2)
    result = _generate(conn)
    slots = _main_slots(conn)
    tue = WEEK + timedelta(days=1)

    monday_cooks = {slots[(WEEK, "lunch")].recipe_id, slots[(WEEK, "dinner")].recipe_id}
    assert monday_cooks == {batch_id, quick_id}  # batch preferred, then the other recipe
    source = slots[(WEEK, "lunch")] if slots[(WEEK, "lunch")].recipe_id == batch_id else slots[(WEEK, "dinner")]
    leftovers = [s for s in slots.values() if s.batch_source_slot_id == source.id]
    assert len(leftovers) == 2 and all(s.recipe_id == batch_id for s in leftovers)
    assert {s.date for s in leftovers} <= {WEEK, tue}
    # Batch eaten up and the quick recipe can't repeat within 7 days: the rest stays empty.
    assert all(d > WEEK for d, _st, _r in result.unfilled)
    assert result.leftovers == 2


def test_non_cooking_day_needs_quick_meal(conn):
    slow, quick = _add(conn, _main("Pomalé", minutes=60), _main("Rychlé", minutes=15))
    _settings(conn, cooking_days=[2], quick_meal_max_mins=20)
    state = planner.PlanState.load(conn, WEEK)
    monday, wednesday = WEEK, WEEK + timedelta(days=2)
    assert any("moc dlouhé" in v for v in planner.violations(state, monday, "lunch", state.recipes[slow]))
    assert not planner.violations(state, monday, "lunch", state.recipes[quick])
    assert not planner.violations(state, wednesday, "lunch", state.recipes[slow])
    # Breakfasts and snacks are not limited.
    assert not any("moc dlouhé" in v for v in
                   planner.violations(state, monday, "breakfast", state.candidates["breakfast"][0]))


def test_empty_cooking_days_means_cook_every_day(conn):
    _add(conn, *[_main(f"Várka {i}", minutes=60, batch_friendly=True) for i in range(14)])
    _settings(conn, cooking_days=[])
    result = _generate(conn)
    assert result.leftovers == 0
    assert len(_main_slots(conn)) == 14


def test_leftovers_fill_cooking_day_when_nothing_can_be_cooked(conn):
    (batch_id,) = _add(conn, _main("Guláš", minutes=60, batch_friendly=True))
    _settings(conn, cooking_days=[5, 6])  # Sat, Sun
    _generate(conn)
    slots = _main_slots(conn)
    sunday = WEEK + timedelta(days=6)
    # Saturday cooks the only recipe; Sunday may not repeat it, so it eats Saturday's batch.
    assert slots[(sunday, "lunch")].is_leftover and slots[(sunday, "lunch")].recipe_id == batch_id


def test_leftover_variety_prefers_other_batch(conn):
    a, b = _add(conn, _main("A", minutes=60, batch_friendly=True, main_protein="kure"),
                _main("B", minutes=60, batch_friendly=True, main_protein="hovezi"))
    _settings(conn, cooking_days=[0], batch_max_leftovers=2)
    _generate(conn)
    slots = _main_slots(conn)
    tue = WEEK + timedelta(days=1)
    # Monday cooks A and B; Tuesday lunch and dinner get one of each, not the same twice.
    assert {slots[(tue, "lunch")].recipe_id, slots[(tue, "dinner")].recipe_id} == {a, b}


def test_disliked_ingredient_is_hard_rule(conn):
    beans, other = _add(conn, _main("Fazolová", ingredient="Červené fazole"), _main("Jiná"))
    _settings(conn, disliked_ingredients=["Fazole"], cooking_days=[])
    state = planner.PlanState.load(conn, WEEK)
    assert any("neoblíbené" in v for v in planner.violations(state, WEEK, "lunch", state.recipes[beans]))
    assert not planner.violations(state, WEEK, "lunch", state.recipes[other])


def test_ai_request_on_cooking_and_other_days(conn):
    _settings(conn, cooking_days=[2], quick_meal_max_mins=20, food_style="Domácí jídla",
              disliked_ingredients=["houby"])
    state = planner.PlanState.load(conn, WEEK)
    monday = planner.build_ai_request(state, WEEK, "lunch")
    wednesday = planner.build_ai_request(state, WEEK + timedelta(days=2), "lunch")
    snack = planner.build_ai_request(state, WEEK, "snack_am")
    assert monday.max_total_time_mins == 20 and not monday.batch_friendly
    assert wednesday.max_total_time_mins is None and wednesday.batch_friendly
    assert snack.max_total_time_mins is None and not snack.batch_friendly
    assert monday.food_style == "Domácí jídla" and monday.disliked_ingredients == ["houby"]


def test_ai_quota_only_on_cooking_days(conn):
    _add(conn, *[_main(f"R{i}", minutes=10) for i in range(14)])
    _settings(conn, cooking_days=[5], new_ai_recipes_per_week=2)
    result = _generate(conn, ai=True)
    assert len(result.ai_queue) == 2
    assert all(d.weekday() == 5 for d, _st in result.ai_queue)


# --- LLM with preferences ------------------------------------------------------------------------

def test_prompt_mentions_style_disliked_and_batch():
    text = user_prompt(RecipeRequest(meal_type="main", protein_target_g=40, batch_friendly=True,
                                     food_style="Tortilly a sendviče", disliked_ingredients=["houby", "olivy"]))
    assert "servings = 4" in text and "Tortilly a sendviče" in text and "houby, olivy" in text


def test_llm_retries_when_draft_uses_disliked_ingredient():
    import asyncio
    import json

    def draft(name):
        return json.dumps({
            "title": "Rizoto", "meal_type": "main", "servings": 2, "prep_time_mins": 5, "cook_time_mins": 20,
            "protein_per_serving_g": 45, "calories_per_serving": 600, "main_protein": "kure", "tags": [],
            "batch_friendly": False, "instructions": "", "advance_prep": [],
            "ingredients": [{"name": name, "quantity": 200, "unit": "g", "category": "zelenina_ovoce"}],
        })

    client = MockLLMClient(responses=[draft("Žampiony (houby)"), draft("Hrášek")])
    req = RecipeRequest(meal_type="main", protein_target_g=40, disliked_ingredients=["houby"])
    result = asyncio.run(client.generate_recipe(req))
    assert result.ingredients[0].name == "Hrášek"
    assert "do not use houby" in client.calls[1][-1]["content"]


def test_mock_batch_request():
    import asyncio

    draft = asyncio.run(MockLLMClient().generate_recipe(
        RecipeRequest(meal_type="main", protein_target_g=40, batch_friendly=True)))
    assert draft.batch_friendly and draft.servings == 4


# --- HTTP: settings and photos -------------------------------------------------------------------

HX = {"HX-Request": "true"}
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path)), headers=HX) as c:
        yield c


def test_settings_cooking_form(client):
    html = client.get("/settings").text
    assert "Vaření a chutě" in html and 'value="2" checked' in html  # Wednesday by default
    resp = client.post("/settings/cooking", data={
        "cooking_days": ["5", "6"], "quick_meal_max_mins": "25", "batch_max_leftovers": "3",
        "leftover_max_days": "3", "food_style": "Sendviče a tortilly",
        "disliked_ingredients": "Houby,  olivy , ,houby",
    })
    assert resp.status_code == 200 and "toast" in resp.headers["HX-Trigger"]
    with client.app.state.db.connection() as conn:
        s = settings_repo.load(conn)
    assert s.cooking_days == [5, 6] and s.quick_meal_max_mins == 25 and s.batch_max_leftovers == 3
    assert s.food_style == "Sendviče a tortilly" and s.disliked_ingredients == ["houby", "olivy"]


def test_settings_cooking_form_rejects_bad_values(client):
    resp = client.post("/settings/cooking", data={"quick_meal_max_mins": "999", "batch_max_leftovers": "2",
                                                  "leftover_max_days": "3", "food_style": ""})
    assert "nic se neuložilo" in resp.text
    with client.app.state.db.connection() as conn:
        assert settings_repo.load(conn).quick_meal_max_mins == 20


def _first_recipe(client):
    with client.app.state.db.connection() as conn:
        return recipes_repo.list_recipes(conn)[0].id


def test_photo_upload_show_and_delete(client):
    rid = _first_recipe(client)
    assert client.get(f"/photos/{rid}").status_code == 404
    resp = client.post(f"/cookbook/{rid}/photo", files={"photo": ("a.jpg", JPEG, "image/jpeg")})
    assert resp.status_code == 204
    photo = client.get(f"/photos/{rid}")
    assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"
    assert photo.content == JPEG
    assert f"/photos/{rid}?v=" in client.get("/cookbook").text
    assert f"/photos/{rid}?v=" in client.get(f"/cookbook/{rid}").text

    # Replacing with another format removes the old file.
    client.post(f"/cookbook/{rid}/photo", files={"photo": ("a.png", PNG, "image/png")})
    assert client.get(f"/photos/{rid}").headers["content-type"] == "image/png"
    assert len(list((client.app.state.photos.directory).iterdir())) == 1

    client.post(f"/cookbook/{rid}/photo/delete")
    assert client.get(f"/photos/{rid}").status_code == 404


def test_photo_rejects_non_images_and_needs_hx(client):
    rid = _first_recipe(client)
    resp = client.post(f"/cookbook/{rid}/photo", files={"photo": ("x.svg", b"<svg onload=alert(1)>", "image/svg+xml")})
    assert resp.status_code == 400
    assert client.post(f"/cookbook/{rid}/photo", files={"photo": ("a.jpg", JPEG, "image/jpeg")},
                       headers={"HX-Request": ""}).status_code == 403
    assert client.post("/cookbook/9999/photo", files={"photo": ("a.jpg", JPEG, "image/jpeg")}).status_code == 404


def test_deleting_recipe_deletes_photo(client):
    rid = _first_recipe(client)
    client.post(f"/cookbook/{rid}/photo", files={"photo": ("a.jpg", JPEG, "image/jpeg")})
    client.post(f"/cookbook/{rid}/delete")
    assert client.app.state.photos.get(rid) is None


def test_icons_shown_without_photo(client):
    assert "🐄" in client.get("/cookbook").text  # chilli: hovězí
