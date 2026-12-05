"""Printable week (A4 portrait list)."""

from __future__ import annotations

from datetime import date, datetime

from app.repositories import recipes as recipes_repo
from app.repositories import slots as slots_repo
from app.schemas import AdvancePrep
from app.services import planner, printout

WEEK = date(2026, 6, 1)  # a Monday
HX = {"HX-Request": "true"}


def _db(client):
    return client.app.state.db


def _recipe_id(conn, part):
    return next(r.id for r in recipes_repo.list_recipes(conn) if part in r.title)


def test_print_page_renders_week(client):
    client.post("/planner/generate", data={"week": WEEK.isoformat()}, headers=HX)
    html = client.get(f"/planner/print?week={WEEK}").text
    assert "Jídelníček <span>1. 6. – 7. 6. 2026</span>" in html
    assert html.count('<section class="day">') == 7
    assert "Pondělí" in html and "Neděle" in html
    assert "Cíl bílkovin za den:" in html and "Osoba 1 <b>" in html
    assert "jako včera" in html  # breakfasts/snacks repeat in runs
    assert "data-print" in html and "print.css" in html


def test_empty_week_prints_dashes(client):
    html = client.get(f"/planner/print?week={WEEK}").text
    assert html.count('<li class="empty">') == 35
    assert "Připravit předem" not in html


def test_leftovers_and_batch_marked(client):
    with _db(client).connection() as conn:
        chilli = _recipe_id(conn, "chilli")
    client.post(f"/planner/slot/{WEEK}/lunch/set", data={"recipe_id": chilli}, headers=HX)
    with _db(client).connection() as conn:
        source = slots_repo.get(conn, WEEK, "lunch")
    client.post("/planner/slot/2026-06-03/lunch/leftover", data={"source_slot_id": source.id}, headers=HX)
    client.post(f"/planner/slot/{WEEK}/dinner/leftover", data={"source_slot_id": source.id}, headers=HX)
    html = client.get(f"/planner/print?week={WEEK}").text
    assert "Vařit na 3×" in html
    assert "zbytky z pondělí" in html  # Wednesday lunch
    assert "zbytky z oběda" in html  # Monday dinner


def test_prep_items_when_and_order(client):
    with _db(client).connection() as conn:
        rid = _recipe_id(conn, "chilli")
        recipe = recipes_repo.get(conn, rid)
    view_recipe = recipe.model_copy(update={"advance_prep": [AdvancePrep(action="Namočit fazole", hours_before=12)]})
    with _db(client).connection() as conn:
        slots_repo.upsert(conn, date(2026, 6, 3), "lunch", rid, None)
        view = planner.build_week_view(conn, WEEK, today=WEEK)
    for day in view.days:
        for v in day.slots:
            if v.recipe and v.recipe.id == rid:
                v.recipe = view_recipe
    items = printout.prep_items(view)
    assert [(i.when, i.action, i.meal) for i in items] == [("Út 2. 6. večer", "Namočit fazole", "St 3. 6. oběd")]
    assert items[0].due == datetime(2026, 6, 3, 0, 0)  # 12 h before lunch: the night before


def test_when_labels():
    assert printout._when(datetime(2026, 6, 2, 8)) == "Út 2. 6. ráno"
    assert printout._when(datetime(2026, 6, 2, 13)) == "Út 2. 6. odpoledne"
    assert printout._when(datetime(2026, 6, 2, 19)) == "Út 2. 6. večer"
    assert printout._when(datetime(2026, 6, 3, 3)) == "Út 2. 6. večer"


def test_menu_has_print_link(client):
    html = client.get(f"/?week={WEEK}").text
    assert f'href="/planner/print?week={WEEK}"' in html and "Vytisknout týden" in html
