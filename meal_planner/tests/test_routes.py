"""Planner and cookbook pages through HTTP (HTMX requests)."""

from __future__ import annotations

import json
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app
from app.repositories import recipes as recipes_repo
from app.repositories import slots as slots_repo
from app.schemas import RecipeIn

WEEK = "2026-06-01"
HX = {"HX-Request": "true"}


def _client(tmp_path, **config):
    return TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path, **config)), headers=HX)


@pytest.fixture
def client(tmp_path):
    with _client(tmp_path) as c:
        yield c


@pytest.fixture
def ai_client(tmp_path):
    with _client(tmp_path, use_mock_llm=True) as c:
        yield c


def _db(c):
    return c.app.state.db


def _slots(c):
    with _db(c).connection() as conn:
        return {(s.date.isoformat(), s.slot_type): s for s in
                slots_repo.list_range(conn, date(2026, 5, 1), date(2026, 7, 31))}


def _recipe_id(c, title_part):
    with _db(c).connection() as conn:
        return next(r.id for r in recipes_repo.list_recipes(conn) if title_part in r.title)


# --- Planner page ---------------------------------------------------------------------------

def test_planner_grid(client):
    html = client.get(f"/?week={WEEK}").text
    assert html.count('class="slot"') == 35
    assert "Čerstvé maso 0/3" in html
    assert html.count('data-day-tab="') == 7
    assert "1. 6. – 7. 6. 2026" in html


def test_bad_week_falls_back_to_current(client):
    assert client.get("/?week=garbage").status_code == 200


def test_generate_no_ai(client):
    html = client.post("/planner/generate", data={"week": WEEK}).text
    assert 'id="week"' in html
    assert "Tato jídla se nepodařilo naplánovat" in html
    # First week from scratch: Tuesday has no earlier batch to eat and no quick meal left.
    assert len(re.findall(r"<li>[^<]*(oběd|večeře):", html)) == 2
    assert len(_slots(client)) == 33
    assert "Čerstvé maso 3/3" in html
    assert "🍳 Vaří se" in html and "Zbytky / rychlovka" in html
    # The next week builds on this week's weekend batches and fills completely.
    resp = client.post("/planner/generate", data={"week": "2026-06-08"})
    assert len(_slots(client)) == 33 + 35
    assert "8× zbytky" in json.loads(resp.headers["HX-Trigger"])["toast"]["message"]


def test_generate_with_ai_runs_step_by_step(ai_client):
    html = ai_client.post("/planner/generate", data={"week": WEEK}).text
    steps = 0
    while "generate/ai-step" in html:
        form = dict(re.findall(r'name="(\w+)" value="([^"]*)"', html))
        form["notes"] = form["notes"].replace("&#34;", '"')
        html = ai_client.post("/planner/generate/ai-step", data=form).text
        steps += 1
        assert steps < 20
    assert steps >= 2
    assert len(_slots(ai_client)) == 35
    with _db(ai_client).connection() as conn:
        drafts = recipes_repo.list_recipes(conn, status="draft")
    assert len(drafts) == steps and all(d.source == "ai" for d in drafts)
    assert "AI návrh" in html
    # The fridge budget held: the mock gives a meatless recipe once meat is used up.
    assert "Čerstvé maso 3/3" in html


def test_ai_step_skips_slot_filled_meanwhile(ai_client):
    lentils = _recipe_id(ai_client, "Čočka")
    with _db(ai_client).connection() as conn:
        slots_repo.upsert(conn, date(2026, 6, 1), "lunch", lentils)
    ai_client.post("/planner/generate/ai-step", data={
        "week": WEEK, "queue": "2026-06-01|lunch", "notes": "[]", "done": 0, "total": 1,
    })
    assert _slots(ai_client)[(WEEK, "lunch")].recipe_id == lentils


# --- Slot actions ------------------------------------------------------------------------------

def test_swap_modal_lists_candidates_with_warnings(client):
    chicken = _recipe_id(client, "tortilly")
    client.post(f"/planner/slot/{WEEK}/lunch/set", data={"recipe_id": chicken})
    html = client.get(f"/planner/slot/{WEEK}/dinner/swap").text
    assert html.count("hx-post=") >= 8  # 8 seed mains
    assert "Kuřecí tortilly" in html
    assert "Na nevařící den moc dlouhé" in html  # Monday isn't a cooking day by default
    assert "Opakuje se do 7 dnů" in html


def test_set_and_clear_slot(client):
    chicken = _recipe_id(client, "tortilly")
    html = client.post(f"/planner/slot/{WEEK}/lunch/set", data={"recipe_id": chicken}).text
    assert "Kuřecí tortilly se zeleninou" in html
    assert 'id="modal" hx-swap-oob="true"' in html
    assert _slots(client)[(WEEK, "lunch")].recipe_id == chicken
    client.post(f"/planner/slot/{WEEK}/lunch/clear")
    assert (WEEK, "lunch") not in _slots(client)


def test_set_unknown_recipe_404(client):
    assert client.post(f"/planner/slot/{WEEK}/lunch/set", data={"recipe_id": 9999}).status_code == 404
    assert client.post(f"/planner/slot/{WEEK}/brunch/set", data={"recipe_id": 1}).status_code == 404
    assert client.post("/planner/slot/not-a-date/lunch/set", data={"recipe_id": 1}).status_code == 404


def test_leftover_flow(client):
    chilli = _recipe_id(client, "chilli")
    client.post(f"/planner/slot/{WEEK}/dinner/set", data={"recipe_id": chilli})
    source_id = _slots(client)[(WEEK, "dinner")].id

    modal = client.get("/planner/slot/2026-06-02/lunch/leftover").text
    assert "Hovězí chilli con carne" in modal and f'"source_slot_id": {source_id}' in modal

    html = client.post("/planner/slot/2026-06-02/lunch/leftover", data={"source_slot_id": source_id}).text
    assert "Zbytky" in html and "Vařit na 2×" in html
    leftover = _slots(client)[("2026-06-02", "lunch")]
    assert leftover.batch_source_slot_id == source_id and leftover.recipe_id == chilli

    # Clearing the source asks for confirmation (client side) and clears the leftover.
    assert "Smažou se i navázané zbytky: Út 2. 6. oběd" in html
    client.post(f"/planner/slot/{WEEK}/dinner/clear")
    assert _slots(client) == {}


def test_invalid_leftover_shows_error_toast(client):
    sandwich = _recipe_id(client, "Club sandwich")  # not batch friendly
    client.post(f"/planner/slot/{WEEK}/dinner/set", data={"recipe_id": sandwich})
    source_id = _slots(client)[(WEEK, "dinner")].id
    resp = client.post("/planner/slot/2026-06-02/lunch/leftover", data={"source_slot_id": source_id})
    assert resp.status_code == 200
    assert "toast" in resp.headers["HX-Trigger"] and "error" in resp.headers["HX-Trigger"]
    assert ("2026-06-02", "lunch") not in _slots(client)


def test_ai_slot(ai_client):
    resp = ai_client.post(f"/planner/slot/{WEEK}/dinner/ai", data={"hint": "něco s rybou"})
    assert resp.status_code == 200
    slot = _slots(ai_client)[(WEEK, "dinner")]
    with _db(ai_client).connection() as conn:
        assert recipes_repo.get(conn, slot.recipe_id).status == "draft"
    assert "AI návrh" in resp.text


def test_ai_slot_without_ai(client):
    resp = client.post(f"/planner/slot/{WEEK}/dinner/ai", data={"hint": ""})
    assert "error" in resp.headers["HX-Trigger"]


def test_ai_actions_hidden_without_ai(client, tmp_path):
    assert "Navrhnout AI" not in client.get(f"/planner/slot/{WEEK}/dinner/swap").text
    assert "Vytvořit recept pomocí AI" not in client.get("/cookbook/add").text
    assert 'href="/cookbook/new"' in client.get("/cookbook").text  # Přidat goes straight to the editor


def test_clear_week(client):
    client.post("/planner/generate", data={"week": WEEK})
    client.post("/planner/clear-week", data={"week": WEEK})
    assert _slots(client) == {}


# --- Cookbook -------------------------------------------------------------------------------------

def test_cookbook_list_and_filters(client):
    html = client.get("/cookbook").text
    assert "21 receptů" in html
    assert "1 recept" in client.get("/cookbook/list", params={"q": "quesadilly"}).text
    # Diacritics-insensitive search in titles and ingredients: "kure" finds "Kuře", "Kuřecí prsa"
    found = client.get("/cookbook/list", params={"q": "kure"}).text
    assert "Kuře na paprice" in found and "Kuřecí tortilly" in found
    snacks = client.get("/cookbook/list", params={"meal_type": "snack"}).text
    assert "3 recepty" in snacks
    strong = client.get("/cookbook/list", params={"meal_type": "main", "min_protein": "60"}).text
    assert "4 recepty" in strong  # tortilly 65, chilli 64, paprika 61, club 60
    quick = client.get("/cookbook/list", params={"max_time": "15"}).text
    assert "Řecký jogurt s müsli" in quick and "chilli" not in quick
    assert "Žádný recept" in client.get("/cookbook/list", params={"favorites": "on"}).text


def _form(**overrides):
    data = {
        "title": "Test kuře", "meal_type": "main", "main_protein": "kure", "servings": "2",
        "protein_per_serving_g": "45,5", "prep_time_mins": "10", "cook_time_mins": "20",
        "calories_per_serving": "600", "rating": "4", "tags": "rychlé, test",
        "instructions": "1. Uvařit.\r\n2. Sníst.", "notes": "",
        "ing_name": ["Kuřecí prsa", "Rýže", ""], "ing_quantity": ["400", "150", ""],
        "ing_unit": ["g", "g", "g"], "ing_category": ["maso_ryby", "trvanlive", "ostatni"],
        "prep_action": ["Rozmrazit kuře"], "prep_hours": ["12"],
        "action": "save", "is_favorite": "on",
    }
    data.update(overrides)
    return data


def test_create_recipe(client):
    resp = client.post("/cookbook/new", data=_form())
    assert resp.status_code == 200
    location = resp.headers["HX-Redirect"]
    recipe_id = int(location.rsplit("/", 1)[1])
    with _db(client).connection() as conn:
        r = recipes_repo.get(conn, recipe_id)
    assert r.status == "saved" and r.source == "manual"
    assert r.protein_per_serving_g == 45.5
    assert [i.name for i in r.ingredients] == ["Kuřecí prsa", "Rýže"]
    assert r.advance_prep[0].hours_before == 12
    assert r.instructions == "1. Uvařit.\n2. Sníst."
    assert r.is_favorite and r.rating == 4 and r.tags == ["rychlé", "test"]
    detail = client.get(location).text
    assert "Rozmrazit kuře (12 h předem)" in detail


def test_create_recipe_validation_errors(client):
    resp = client.post("/cookbook/new", data=_form(title="", ing_name=["Mouka"], ing_quantity=["abc"],
                                                     ing_unit=["g"], ing_category=["trvanlive"]))
    assert resp.status_code == 200
    assert "HX-Redirect" not in resp.headers
    assert "Recept nejde uložit" in resp.text
    assert "Název" in resp.text and "množství" in resp.text
    assert 'value="Mouka"' in resp.text  # input kept


def test_ingress_redirect_includes_prefix(tmp_path):
    with _client(tmp_path) as c:
        resp = c.post("/cookbook/new", data=_form(), headers={"X-Ingress-Path": "/api/hassio_ingress/xyz"})
        assert resp.headers["HX-Redirect"].startswith("/api/hassio_ingress/xyz/cookbook/")


def test_edit_and_publish_draft(client):
    with _db(client).connection() as conn:
        seed = recipes_repo.list_recipes(conn)[0]
        draft_id = recipes_repo.create(conn, RecipeIn(**seed.model_dump(include=set(RecipeIn.model_fields))),
                                       status="draft", source="ai")
    form_html = client.get(f"/cookbook/{draft_id}/edit").text
    assert "Uložit do kuchařky" in form_html
    client.post(f"/cookbook/{draft_id}/edit", data=_form(title="Upravený", action="save"))
    with _db(client).connection() as conn:
        assert recipes_repo.get(conn, draft_id).status == "draft"
    client.post(f"/cookbook/{draft_id}/edit", data=_form(title="Upravený", action="publish"))
    with _db(client).connection() as conn:
        r = recipes_repo.get(conn, draft_id)
    assert r.status == "saved" and r.title == "Upravený"


def test_delete_recipe_clears_slots(client):
    chilli = _recipe_id(client, "chilli")
    client.post(f"/planner/slot/{WEEK}/dinner/set", data={"recipe_id": chilli})
    source_id = _slots(client)[(WEEK, "dinner")].id
    client.post("/planner/slot/2026-06-02/lunch/leftover", data={"source_slot_id": source_id})
    detail = client.get(f"/cookbook/{chilli}").text
    assert "Je naplánovaný (Po 1. 6. večeře, Út 2. 6. oběd)" in detail
    resp = client.post(f"/cookbook/{chilli}/delete")
    assert resp.headers["HX-Redirect"] == "/cookbook"
    assert _slots(client) == {}
    assert client.get(f"/cookbook/{chilli}").status_code == 404


def test_cookbook_ai_creates_draft(ai_client):
    resp = ai_client.post("/cookbook/ai", data={"meal_type": "snack", "main_protein": "mlecne",
                                                "max_time": "10", "hint": "sladké"})
    location = resp.headers["HX-Redirect"]
    assert location.endswith("/edit")
    recipe_id = int(location.split("/")[-2])
    with _db(ai_client).connection() as conn:
        r = recipes_repo.get(conn, recipe_id)
    assert r.status == "draft" and r.meal_type == "snack" and r.total_time_mins <= 10


def test_ai_text_is_escaped(client):
    with _db(client).connection() as conn:
        seed = recipes_repo.list_recipes(conn)[0]
        data = seed.model_dump(include=set(RecipeIn.model_fields))
        data.update(title="<script>alert(1)</script>", instructions="<img src=x onerror=alert(1)>\nKrok 2")
        rid = recipes_repo.create(conn, RecipeIn(**data), status="draft", source="ai")
    html = client.get(f"/cookbook/{rid}").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert "<img src=x" not in html


def test_editor_pages_render(client):
    assert "Nový recept" in client.get("/cookbook/new?meal_type=snack").text
    rid = _recipe_id(client, "chilli")
    html = client.get(f"/cookbook/{rid}/edit").text
    assert html.count('name="ing_name"') == 8 + 1  # 8 rows + the <template> row
    assert client.get("/cookbook/9999").status_code == 404


def test_meal_cards_open_the_meal_sheet(client):
    html = client.get(f"/?week={WEEK}").text
    assert len(re.findall(r'hx-get="/planner/slot/[\d-]+/\w+"', html)) == 35  # every card, empty or planned
    assert "slot-menu" in html  # only the week menu (Vyčistit týden) is left as a dropdown
    assert html.count("details class=\"slot-menu") == 1


def test_meal_sheet_for_empty_main_slot(client):
    html = client.get(f"/planner/slot/{WEEK}/lunch").text
    assert "Vybrat z kuchařky" in html and "Zbytky z dřívějška" in html
    assert "Vyčistit" not in html  # nothing to clear yet


def test_meal_sheet_bad_slot_404(client):
    assert client.get(f"/planner/slot/{WEEK}/brunch").status_code == 404
    assert client.get("/planner/slot/not-a-date/lunch").status_code == 404
