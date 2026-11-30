"""Shopping list: aggregation, rounding, formatting, export (golden), warnings (SPEC §7.6, §7.7)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app
from app.repositories import orders as orders_repo
from app.repositories import recipes as recipes_repo
from app.repositories import slots as slots_repo
from app.repositories.orders import OrderItem
from app.repositories.slots import Slot
from app.schemas import Person, Recipe
from app.services import batch
from app.services.orders import attach_warnings, days_ago_text
from app.services.shopping import (
    ShoppingLine,
    aggregate,
    export_text,
    format_quantity,
    round_quantity,
    scaled_recipes,
)

GOLDEN = Path(__file__).parent / "golden" / "export.txt"
PERSONS = [
    Person(id=1, name="A", daily_protein_target_g=160, portion_factor=1.2),
    Person(id=2, name="B", daily_protein_target_g=110, portion_factor=0.8),
]


def _recipe(rid, ingredients, servings=2):
    return Recipe.model_validate({
        "id": rid, "status": "saved", "source": "manual", "created_at": "", "updated_at": "",
        "title": f"R{rid}", "meal_type": "main", "servings": servings, "prep_time_mins": 1,
        "cook_time_mins": 1, "protein_per_serving_g": 45, "calories_per_serving": 500,
        "main_protein": "jine", "tags": [], "batch_friendly": True, "instructions": "", "advance_prep": [],
        "ingredients": [{"name": n, "quantity": q, "unit": u, "category": c} for n, q, u, c in ingredients],
    })


def _slot(sid, day=date(2026, 6, 1), recipe_id=1, source=None, slot_type="lunch"):
    return Slot(id=sid, date=day, slot_type=slot_type, recipe_id=recipe_id, batch_source_slot_id=source)


# --- Rounding & formatting ---------------------------------------------------------------------

@pytest.mark.parametrize("qty, unit, expected", [
    (12, "g", 10), (15, "g", 20), (3, "g", 10), (1004, "g", 1000), (1196, "ml", 1200),
    (2.2, "ks", 3), (2.0, "ks", 2), (0.4, "ks", 1),
])
def test_round_quantity(qty, unit, expected):
    assert round_quantity(qty, unit) == expected


@pytest.mark.parametrize("qty, unit, expected", [
    (400, "g", "400 g"), (1200, "g", "1,2 kg"), (1250, "g", "1,25 kg"), (1000, "g", "1 kg"),
    (1500, "ml", "1,5 l"), (990, "ml", "990 ml"), (12, "ks", "12 ks"),
])
def test_format_quantity(qty, unit, expected):
    assert format_quantity(qty, unit) == expected


# --- Scaling & aggregation ---------------------------------------------------------------------

def test_scale_by_portion_factors_and_servings():
    recipes = {1: _recipe(1, [("Rýže", 150, "g", "trvanlive")], servings=2),
               2: _recipe(2, [("Rýže", 100, "g", "trvanlive")], servings=4)}
    scaled = scaled_recipes([_slot(1, recipe_id=1), _slot(2, recipe_id=2)], recipes, PERSONS, {})
    # sum of factors = 2.0 -> a 2-serving recipe x1, a 4-serving recipe x0.5
    assert [s for _r, s in scaled] == [pytest.approx(1.0), pytest.approx(0.5)]
    (line,) = aggregate(scaled)
    assert line.quantity == pytest.approx(200) and line.quantity_text == "200 g"


def test_batch_source_buys_for_leftovers_and_leftovers_buy_nothing():
    recipes = {1: _recipe(1, [("Hovězí mleté maso", 800, "g", "maso_ryby")], servings=4)}
    source = _slot(10)
    leftover_this_week = _slot(11, day=date(2026, 6, 2), source=10)
    # Another leftover of the same source falls into next week: still bought with the source.
    counts = {10: 2}
    scaled = scaled_recipes([source, leftover_this_week], recipes, PERSONS, counts)
    assert len(scaled) == 1
    assert scaled[0][1] == pytest.approx(batch.shopping_scale(2, PERSONS) / 4)  # (1+2) x 2.0 / 4 = 1.5
    (line,) = aggregate(scaled)
    assert line.quantity_text == "1,2 kg"


def test_merge_normalized_names_and_keep_unit_conflicts_apart():
    r = _recipe(1, [
        ("Kuřecí prsa", 400, "g", "maso_ryby"),
        ("  kuřecí   PRSA ", 300, "g", "maso_ryby"),
        ("Mléko", 200, "ml", "mlecne_vejce"),
        ("mléko", 1, "ks", "mlecne_vejce"),
    ])
    lines = aggregate([(r, 1.0)])
    by_unit = {(l.normalized_name, l.unit): l for l in lines}
    assert by_unit[("kuřecí prsa", "g")].quantity == 700
    assert by_unit[("kuřecí prsa", "g")].name == "Kuřecí prsa"  # first spelling, capitalized
    assert ("mléko", "ml") in by_unit and ("mléko", "ks") in by_unit
    assert len(lines) == 3


def test_staples_brands_and_category_order():
    r = _recipe(1, [
        ("Těstoviny", 400, "g", "trvanlive"),
        ("Sůl", 5, "g", "trvanlive"),
        ("Olivový  olej", 15, "ml", "trvanlive"),
        ("Brokolice", 500, "g", "zelenina_ovoce"),
        ("kuřecí prsa", 600, "g", "maso_ryby"),
        ("Hrášek mražený", 200, "g", "mrazene"),
        ("Chléb", 300, "g", "pecivo"),
    ])
    lines = aggregate([(r, 1.0)], staples=["sůl", "olivový olej"], brands={"Kuřecí prsa": "Vodňanské kuře"})
    assert [l.name for l in lines] == ["Kuřecí prsa", "Brokolice", "Chléb", "Hrášek mražený", "Těstoviny"]
    assert lines[0].brand == "Vodňanské kuře"


# --- Export (golden file) -------------------------------------------------------------------------

def _line(name, qty, unit, category, brand=None, in_fridge=False):
    return ShoppingLine(key=f"{name.lower()}|{unit}", name=name, quantity=qty, unit=unit,
                        category=category, brand=brand, in_fridge=in_fridge)


def test_export_matches_golden_file():
    lines = [
        _line("Kuřecí prsa", 1196, "g", "maso_ryby", "Vodňanské kuře"),
        _line("Losos filet", 400, "g", "maso_ryby"),
        _line("Cottage cheese", 900, "g", "mlecne_vejce", "Madeta Jihočeský Cottage"),
        _line("Vejce", 11.2, "ks", "mlecne_vejce", "Vejce z volného chovu 10 ks"),
        _line("Brokolice", 500, "g", "zelenina_ovoce"),
        _line("Těstoviny", 400, "g", "trvanlive", in_fridge=True),  # at home: left out, category omitted
    ]
    assert export_text(lines) == GOLDEN.read_text(encoding="utf-8").rstrip("\n")


def test_export_with_nothing_to_buy():
    assert export_text([_line("Vejce", 6, "ks", "mlecne_vejce", in_fridge=True)]) == \
        "Prosím přidej do košíku tyto položky:"


# --- Order warnings ----------------------------------------------------------------------------------

WINDOWS = {"maso_ryby": 3, "pecivo": 3, "mlecne_vejce": 7, "zelenina_ovoce": 7,
           "trvanlive": 30, "mrazene": 30, "ostatni": 30}
TODAY = date(2026, 6, 10)


def _ordered(name, qty, unit, category, days_ago):
    when = datetime(2026, 6, 10, 9, 0, tzinfo=timezone.utc) - timedelta(days=days_ago)
    return OrderItem(name, qty, unit, category, when)


@pytest.mark.parametrize("category, days_ago, warned", [
    ("maso_ryby", 3, True), ("maso_ryby", 4, False),
    ("pecivo", 2, True), ("pecivo", 5, False),
    ("mlecne_vejce", 7, True), ("mlecne_vejce", 8, False),
    ("trvanlive", 30, True), ("trvanlive", 31, False),
])
def test_warning_respects_category_window(category, days_ago, warned):
    line = _line("Věc", 100, "g", category)
    attach_warnings([line], [_ordered("věc", 1200, "g", category, days_ago)], WINDOWS, TODAY)
    assert (line.warning is not None) == warned


def test_warning_text_and_latest_order_wins():
    line = _line("Kuřecí prsa", 600, "g", "maso_ryby")
    recent = [  # newest first
        _ordered("  kuřecí PRSA", 1200, "g", "maso_ryby", 2),
        _ordered("Kuřecí prsa", 500, "g", "maso_ryby", 3),
    ]
    attach_warnings([line], recent, WINDOWS, TODAY)
    assert line.warning == "Objednáno 1,2 kg před 2 dny — zkontroluj lednici."


def test_days_ago_text():
    assert [days_ago_text(d) for d in (0, 1, 2, 5)] == ["dnes", "před 1 dnem", "před 2 dny", "před 5 dny"]


# --- HTTP ------------------------------------------------------------------------------------------------

HX = {"HX-Request": "true"}
WEEK = "2026-06-08"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path)), headers=HX) as c:
        yield c


def _plan(client, *entries):
    """entries: (day_iso, slot_type, title fragment)"""
    with client.app.state.db.connection() as conn:
        recipes = recipes_repo.list_recipes(conn)
        for day, slot_type, fragment in entries:
            recipe = next(r for r in recipes if fragment in r.title)
            slots_repo.upsert(conn, date.fromisoformat(day), slot_type, recipe.id)


def _form(text):
    return dict(re.findall(r'name="(week|days_submitted)" value="([^"]*)"', text))


def test_shopping_page_lists_week(client):
    _plan(client, ("2026-06-08", "lunch", "Kuře na paprice"), ("2026-06-09", "breakfast", "Overnight"))
    html = client.get(f"/shopping?week={WEEK}").text
    assert "Maso a ryby" in html and "Kuřecí prsa" in html
    # 4-serving recipe, no leftovers linked: 800 g x (2.0 portions / 4 servings) = 400 g
    assert re.search(r"Kuřecí prsa</span>\s*<span[^>]*>400 g<", html)
    assert "Mletá paprika" not in html  # staple
    assert "Prosím přidej do košíku tyto položky:" in html


def test_untick_day_removes_its_meals(client):
    _plan(client, ("2026-06-08", "lunch", "Kuřecí tortilly"), ("2026-06-09", "lunch", "Quesadilly"))
    html = client.get("/shopping/list", params={"week": WEEK, "days_submitted": "1", "days": ["2026-06-09"]}).text
    assert "Červené fazole" in html and "Kuřecí prsa" not in html
    none = client.get("/shopping/list", params={"week": WEEK, "days_submitted": "1"}).text
    assert "Na vybrané dny není nic naplánováno" in none


def test_fridge_check_excludes_from_export(client):
    _plan(client, ("2026-06-08", "lunch", "Kuřecí tortilly"))
    key = "kuřecí prsa|g"
    html = client.post("/shopping/check", data={"week": WEEK, "key": key, "in_fridge": "1"}).text
    export = re.search(r'<textarea id="export-text"[^>]*>(.*?)</textarea>', html, re.S).group(1)
    assert "Kuřecí prsa" not in export and "Tortilly celozrnné" in export
    assert "line-through" in html
    # Stored per week: still checked on reload, not in other weeks.
    assert "line-through" in client.get(f"/shopping?week={WEEK}").text
    html = client.post("/shopping/check", data={"week": WEEK, "key": key, "in_fridge": "0"}).text
    assert "Kuřecí prsa" in re.search(r'<textarea id="export-text"[^>]*>(.*?)</textarea>', html, re.S).group(1)


def test_mark_ordered_history_and_warnings(client):
    _plan(client, ("2026-06-08", "lunch", "Kuřecí tortilly"))
    resp = client.post("/shopping/order", data={"week": WEEK})
    assert "Objednávka uložena" in json.loads(resp.headers["HX-Trigger"])["toast"]["message"]
    assert 'id="order-history"' in resp.text and 'hx-swap-oob="true"' in resp.text
    with client.app.state.db.connection() as conn:
        (order,) = orders_repo.list_orders(conn)
    assert order.item_count >= 5 and "Kuřecí prsa – 350 g" in order.export_text
    # The same items now carry a "recently ordered" warning.
    html = client.get(f"/shopping?week={WEEK}").text
    assert "Objednáno 350 g dnes — zkontroluj lednici." in html

    client.post(f"/shopping/orders/{order.id}/delete")
    with client.app.state.db.connection() as conn:
        assert orders_repo.list_orders(conn) == []


def test_mark_ordered_with_nothing_to_buy(client):
    resp = client.post("/shopping/order", data={"week": WEEK})
    assert "error" in resp.headers["HX-Trigger"]


def test_brand_appears_in_export(client):
    _plan(client, ("2026-06-08", "lunch", "Kuřecí tortilly"))
    client.post("/settings/brands", data={"ingredient_name": "kuřecí prsa", "preferred_product": "Vodňanské kuře"})
    html = client.get(f"/shopping?week={WEEK}").text
    assert "Kuřecí prsa – 350 g (preferuji: Vodňanské kuře)" in html
