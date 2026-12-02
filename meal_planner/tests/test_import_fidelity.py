"""Faithful import: exact amounts copied, original instructions kept, source wording for conversions."""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db as db_module
from app.config import Config
from app.db import init_db, migrate
from app.llm.mock import MockLLMClient
from app.llm.openai import OpenAIClient
from app.main import create_app
from app.repositories import recipes as recipes_repo
from app.schemas import RecipeIn
from app.services import importer
from app.services.importer import (
    exact_amount,
    exact_count,
    iso_minutes,
    servings_from,
    source_from_text,
)

HX = {"HX-Request": "true"}
PUBLIC = "93.184.216.34"


# --- Parsing helpers -----------------------------------------------------------------------------

@pytest.mark.parametrize("line, expected", [
    ("500 g hovězí kližky", (500, "g")),
    ("1,5 kg brambor", (1500, "g")),
    ("1.5 kg brambor", (1500, "g")),
    ("25 dkg másla", (250, "g")),
    ("2 dl smetany", (200, "ml")),
    ("0,5 l mléka", (500, "ml")),
    ("3 ks vajec", (3, "ks")),
    ("200g mouky", (200, "g")),
    ("2 lžíce olivového oleje", None),
    ("1 hrnek rýže", None),
    ("2 plechovky rajčat (400 g)", None),   # two numbers: ambiguous
    ("200–250 g sýra", None),               # range
    ("sůl", None),
    ("1 lb chicken", None),
])
def test_exact_amount(line, expected):
    assert exact_amount(line) == expected


@pytest.mark.parametrize("line, expected", [
    ("3 vejce", 3), ("2 cibule", 2), ("2 stroužky česneku", None), ("1 lžíce cukru", None),
    ("500 g masa", None), ("sůl", None),
])
def test_exact_count(line, expected):
    assert exact_count(line) == expected


def test_iso_minutes_and_servings():
    assert iso_minutes("PT1H30M") == 90 and iso_minutes("PT45M") == 45 and iso_minutes("P1DT2H") == 1560
    assert iso_minutes("") is None and iso_minutes("hodina") is None
    assert servings_from("4 porce") == 4 and servings_from("pro 2 osoby") == 2
    assert servings_from("20 kusů") is None and servings_from("") is None


def test_source_from_pasted_text():
    text = ("Babiččina svíčková\n\nSuroviny:\n- 800 g hovězí svíčkové\n• 2 mrkve\nNa omáčku:\n2 dl smetany\n\n"
            "Postup:\n1. Maso očistěte a prošpikujte.\n2) Zeleninu nakrájejte.\n\nKomentáře\nSuper recept!")
    source = source_from_text(text)
    assert source.title == "Babiččina svíčková"
    assert source.ingredient_lines == ["800 g hovězí svíčkové", "2 mrkve", "2 dl smetany"]
    assert source.steps == ["Maso očistěte a prošpikujte.", "Zeleninu nakrájejte."]  # stops at Komentáře


def test_unstructured_text_stays_text():
    source = source_from_text("Jen tak nějaký text bez nadpisů.")
    assert not source.structured and source.prompt_text() == "Jen tak nějaký text bez nadpisů."


# --- End to end through the route -----------------------------------------------------------------

CZ_PAGE = {
    "@type": "Recipe", "name": "Hovězí guláš podle babičky", "recipeYield": "4 porce",
    "prepTime": "PT20M", "cookTime": "PT2H",
    "recipeIngredient": ["500 g hovězí kližky", "2 lžíce olivového oleje", "3 cibule", "1,5 kg brambor",
                         "2 plechovky rajčat (400 g)", "sůl"],
    "recipeInstructions": [
        {"@type": "HowToStep", "text": "Cibuli nakrájejte nadrobno a osmahněte na 2 lžících oleje dozlatova."},
        {"@type": "HowToStep", "text": "Přidejte maso, zaprašte paprikou a duste pod pokličkou 2 hodiny, podlévejte vodou."},
        {"@type": "HowToStep", "text": "Nakonec dochuťte solí a nechte 10 minut odpočinout."},
    ],
}


def _ai_draft(**overrides):
    draft = {
        "title": "Guláš", "meal_type": "main", "servings": 2, "prep_time_mins": 10, "cook_time_mins": 60,
        "protein_per_serving_g": 40, "calories_per_serving": 600, "main_protein": "hovezi", "tags": ["guláš"],
        "batch_friendly": True, "portable": False, "advance_prep": [], "source_language": "cs",
        "instructions": "1. Osmahněte cibuli.\n2. Duste maso.",  # an AI summary: must NOT be used
        "ingredients": [
            {"name": "Hovězí kližka", "quantity": 450, "unit": "g", "category": "maso_ryby",
             "source_text": "500 g hovězí kližky"},                       # wrong amount
            {"name": "Olivový olej", "quantity": 30, "unit": "ml", "category": "trvanlive",
             "source_text": "2 lžíce olivového oleje"},
            {"name": "Cibule", "quantity": 3, "unit": "ks", "category": "zelenina_ovoce", "source_text": "3 cibule"},
            {"name": "Brambory", "quantity": 1500, "unit": "g", "category": "zelenina_ovoce",
             "source_text": "1,5 kg brambor"},
            {"name": "Drcená rajčata", "quantity": 800, "unit": "g", "category": "trvanlive",
             "source_text": "2 plechovky rajčat (400 g)"},
            {"name": "Sůl", "quantity": 1, "unit": "g", "category": "trvanlive", "source_text": "sůl"},
        ],
    }
    draft.update(overrides)
    return json.dumps(draft, ensure_ascii=False)


def _page(recipe):
    return f'<html><head><script type="application/ld+json">{json.dumps(recipe)}</script></head><body></body></html>'


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path, use_mock_llm=True)), headers=HX) as c:
        yield c


def _import_url(client, recipe, responses):
    async def resolve(host, port):
        return [PUBLIC]

    client.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, html=_page(recipe))))
    client.app.state.url_resolver = resolve
    mock = MockLLMClient(responses=list(responses))
    client.app.state.llm = mock
    resp = client.post("/cookbook/import", data={"url": "https://recepty.cz/gulas"})
    assert "HX-Redirect" in resp.headers, resp.headers.get("HX-Trigger")
    rid = int(resp.headers["HX-Redirect"].split("/")[-2])
    with client.app.state.db.connection() as conn:
        return recipes_repo.get(conn, rid), mock


def test_czech_page_is_copied_faithfully(client):
    recipe, mock = _import_url(client, CZ_PAGE, [_ai_draft()])
    assert len(mock.calls) == 1  # nothing to retry
    # Instructions: the source steps word for word, not the AI's summary.
    assert recipe.instructions == (
        "1. Cibuli nakrájejte nadrobno a osmahněte na 2 lžících oleje dozlatova.\n"
        "2. Přidejte maso, zaprašte paprikou a duste pod pokličkou 2 hodiny, podlévejte vodou.\n"
        "3. Nakonec dochuťte solí a nechte 10 minut odpočinout.")
    # Facts the source states win.
    assert recipe.title == "Hovězí guláš podle babičky"
    assert (recipe.servings, recipe.prep_time_mins, recipe.cook_time_mins) == (4, 20, 120)
    by_name = {i.name: i for i in recipe.ingredients}
    # Exact amounts copied 1:1 (the AI's 450 g is corrected), no source note needed.
    assert (by_name["Hovězí kližka"].quantity, by_name["Hovězí kližka"].source_text) == (500, "")
    assert (by_name["Brambory"].quantity, by_name["Brambory"].source_text) == (1500, "")
    assert (by_name["Cibule"].quantity, by_name["Cibule"].source_text) == (3, "")
    # Converted amounts keep the source wording.
    assert by_name["Olivový olej"].quantity == 30
    assert by_name["Olivový olej"].source_text == "2 lžíce olivového oleje"
    assert by_name["Drcená rajčata"].source_text == "2 plechovky rajčat (400 g)"
    assert by_name["Sůl"].source_text == ""  # no amount to explain
    assert recipe.notes == "Zdroj: https://recepty.cz/gulas"


def test_detail_and_editor_show_source_wording(client):
    recipe, _ = _import_url(client, CZ_PAGE, [_ai_draft()])
    assert "Ve zdroji: 2 lžíce olivového oleje" in client.get(f"/cookbook/{recipe.id}").text
    edit = client.get(f"/cookbook/{recipe.id}/edit").text
    assert 'name="ing_source" value="2 lžíce olivového oleje"' in edit
    assert "Ve zdroji: 2 lžíce olivového oleje" in edit


EN_PAGE = {
    "@type": "Recipe", "name": "Beef stew", "recipeYield": "4",
    "recipeIngredient": ["500 g beef", "2 tbsp olive oil"],
    "recipeInstructions": ["Brown the beef for 5 minutes.", "Bake at 180 °C for 90 minutes.", "Rest 10 minutes."],
}


def _en_draft(instructions):
    return _ai_draft(
        title="Hovězí dušené", source_language="en", instructions=instructions,
        ingredients=[
            {"name": "Hovězí maso", "quantity": 500, "unit": "g", "category": "maso_ryby", "source_text": "500 g beef"},
            {"name": "Olivový olej", "quantity": 30, "unit": "ml", "category": "trvanlive", "source_text": "2 tbsp olive oil"},
        ],
    )


def test_good_translation_is_kept(client):
    good = "1. Maso opečte 5 minut.\n2. Pečte při 180 °C 90 minut.\n3. Nechte 10 minut odpočinout."
    recipe, mock = _import_url(client, EN_PAGE, [_en_draft(good)])
    assert recipe.instructions == good and len(mock.calls) == 1
    assert recipe.title == "Hovězí dušené"  # foreign title: the Czech translation is used


def test_lossy_translation_is_retried_then_original_kept(client):
    lossy = "1. Maso opečte.\n2. Upečte a nechte odpočinout."  # merged steps, numbers lost
    recipe, mock = _import_url(client, EN_PAGE, [_en_draft(lossy), _en_draft(lossy)])
    assert len(mock.calls) == 2
    assert "the source has 3 steps" in mock.calls[1][-1]["content"]
    assert recipe.instructions.startswith("1. Brown the beef for 5 minutes.\n2. Bake at 180 °C for 90 minutes.")
    assert "původním jazyce" in recipe.notes


def test_missing_ingredient_is_retried_then_noted(client):
    partial = json.loads(_ai_draft())
    partial["ingredients"] = partial["ingredients"][:4]  # dropped the tomatoes and salt
    recipe, mock = _import_url(client, CZ_PAGE, [json.dumps(partial), json.dumps(partial)])
    assert "2 plechovky rajčat (400 g)" in mock.calls[1][-1]["content"]
    assert "Nezpracované suroviny ze zdroje: 2 plechovky rajčat (400 g); sůl" in recipe.notes


def test_pasted_czech_text_keeps_steps(client):
    text = ("Tvarohové knedlíky\nSuroviny:\n- 250 g tvarohu\n- 1 vejce\nPostup:\n"
            "1. Tvaroh smíchejte s vejcem a nechte 15 minut odpočinout.\n2. Vařte 8 minut.")
    client.app.state.llm = MockLLMClient()
    resp = client.post("/cookbook/import", data={"text": text})
    rid = int(resp.headers["HX-Redirect"].split("/")[-2])
    with client.app.state.db.connection() as conn:
        recipe = recipes_repo.get(conn, rid)
    assert recipe.instructions == "1. Tvaroh smíchejte s vejcem a nechte 15 minut odpočinout.\n2. Vařte 8 minut."
    assert recipe.title == "Tvarohové knedlíky"
    by_source = {i.name: i for i in recipe.ingredients}
    assert by_source["250 g tvarohu"].quantity == 250 and by_source["250 g tvarohu"].source_text == ""
    # The mock parsed "1 vejce" as 100 g (not ks): a conversion, so the source wording is kept.
    assert by_source["1 vejce"].source_text == "1 vejce"


# --- The AI call itself --------------------------------------------------------------------------

def test_import_uses_temperature_zero_and_import_schema():
    mock = MockLLMClient()
    asyncio.run(mock.extract_recipe("Název: X\nSuroviny:\n- 100 g mouky\nPostup:\n1. Upečte."))
    options = mock.options[0]
    assert options["temperature"] == 0.0
    item = options["schema"]["properties"]["ingredients"]["items"]
    assert "source_text" in item["properties"] and "source_language" in options["schema"]["properties"]


def test_openai_payload_for_import():
    """Import: temperature 0 and the import schema. (Generation keeps 0.7: see test_llm.)"""
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": _ai_draft()}}]})

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await OpenAIClient("k", http=http).extract_recipe("Název: Guláš")

    draft = asyncio.run(main())
    assert draft.source_language == "cs"
    (payload,) = seen
    assert payload["temperature"] == 0.0
    schema = payload["response_format"]["json_schema"]["schema"]
    assert "source_text" in schema["properties"]["ingredients"]["items"]["properties"]


# --- Storage ----------------------------------------------------------------------------------------

def test_editor_round_trip_keeps_source_text(client):
    from tests.test_routes import _form

    form = _form(ing_name=["Olivový olej"], ing_quantity=["30"], ing_unit=["ml"], ing_category=["trvanlive"],
                 ing_source=["2 lžíce olivového oleje"])
    resp = client.post("/cookbook/new", data=form)
    rid = int(resp.headers["HX-Redirect"].rsplit("/", 1)[1])
    with client.app.state.db.connection() as conn:
        assert recipes_repo.get(conn, rid).ingredients[0].source_text == "2 lžíce olivového oleje"
    # Old forms without the hidden field still work.
    resp = client.post("/cookbook/new", data=_form())
    assert "HX-Redirect" in resp.headers


def test_migration_005_keeps_ingredients(tmp_path, monkeypatch):
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    for path in sorted(db_module.MIGRATIONS_DIR.glob("00[1-4]_*.sql")):
        shutil.copy(path, old_dir / path.name)
    real_dir = db_module.MIGRATIONS_DIR
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", old_dir)
    path = tmp_path / "v4.db"
    conn = sqlite3.connect(path)
    migrate(conn)
    conn.execute("INSERT INTO recipes (id, title, meal_type, servings, status, source, created_at, updated_at) "
                 "VALUES (5, 'Starý', 'main', 2, 'saved', 'manual', 'x', 'x')")
    conn.execute("INSERT INTO recipe_ingredients (recipe_id, position, name, quantity, unit, category) "
                 "VALUES (5, 0, 'Mouka', 200, 'g', 'trvanlive')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", real_dir)
    database = init_db(path)
    with database.connection() as c:
        (ingredient,) = recipes_repo.get(c, 5).ingredients
    assert (ingredient.name, ingredient.quantity, ingredient.source_text) == ("Mouka", 200, "")


def test_generated_recipes_have_no_source_note(tmp_path):
    database = init_db(tmp_path / "t.db")
    with database.connection() as conn:
        assert all(i.source_text == "" for r in recipes_repo.list_recipes(conn) for i in r.ingredients)
    assert RecipeIn.model_fields["ingredients"].annotation is not None
    assert importer.MAX_CHARS == 30_000
