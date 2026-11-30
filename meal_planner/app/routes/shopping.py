"""Shopping list for a week: fridge checklist, warnings, Rohlik export, order history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Form, Request

from ..repositories import orders as orders_repo
from ..repositories import persons as persons_repo
from ..repositories import recipes as recipes_repo
from ..repositories import settings as settings_repo
from ..repositories import slots as slots_repo
from ..repositories import staples as staples_repo
from ..services import orders as orders_service
from ..services import shopping
from ..services.planner import week_dates, week_start_of
from ..web import render, toast

router = APIRouter()


@dataclass
class ShoppingView:
    week_start: date
    days: list[date]  # all 7
    selected: set[date]
    lines: list[shopping.ShoppingLine]
    export: str

    @property
    def groups(self):
        return shopping.group_by_category(self.lines)

    @property
    def to_buy(self) -> int:
        return sum(1 for l in self.lines if not l.in_fridge)

    @property
    def prev_week(self) -> date:
        return self.week_start - timedelta(days=7)

    @property
    def next_week(self) -> date:
        return self.week_start + timedelta(days=7)


def _parse_week(value, today: date) -> date:
    try:
        return week_start_of(date.fromisoformat(value)) if value else week_start_of(today)
    except ValueError:
        return week_start_of(today)


def _parse_days(values: list[str], submitted: bool, week_start: date) -> set[date]:
    all_days = set(week_dates(week_start))
    if not submitted:
        return all_days
    chosen = set()
    for value in values:
        try:
            chosen.add(date.fromisoformat(value))
        except ValueError:
            continue
    return chosen & all_days


def build_view(conn, week_start: date, selected: set[date], now: datetime) -> ShoppingView:
    settings = settings_repo.load(conn)
    persons = persons_repo.list_persons(conn)
    days = week_dates(week_start)
    slots = [s for s in slots_repo.list_range(conn, days[0], days[-1]) if s.date in selected]
    sources = [s.id for s in slots if not s.is_leftover]
    recipes = recipes_repo.get_many(conn, (s.recipe_id for s in slots))
    lines = shopping.aggregate(
        shopping.scaled_recipes(slots, recipes, persons, slots_repo.leftover_counts(conn, sources)),
        staples=staples_repo.list_staples(conn),
        brands=staples_repo.brand_map(conn),
    )
    at_home = orders_repo.in_fridge_keys(conn, week_start)
    for line in lines:
        line.in_fridge = line.key in at_home
    orders_service.attach_warnings(
        lines,
        orders_service.recent_items(conn, settings.order_warning_days, now),
        settings.order_warning_days,
        now.date(),
    )
    return ShoppingView(week_start, days, selected, lines, shopping.export_text(lines))


async def _view_from_request(request: Request) -> ShoppingView:
    if request.method == "GET":
        params = request.query_params
        week, days, submitted = params.get("week"), params.getlist("days"), "days_submitted" in params
    else:
        form = await request.form()
        week, days, submitted = form.get("week"), form.getlist("days"), "days_submitted" in form
    clock = request.app.state.clock
    week_start = _parse_week(week, clock.today())
    with request.app.state.db.connection() as conn:
        return build_view(conn, week_start, _parse_days(days, submitted, week_start), clock.now())


def _orders(request: Request):
    with request.app.state.db.connection() as conn:
        return orders_repo.list_orders(conn, limit=10)


@router.get("/shopping")
async def shopping_page(request: Request):
    view = await _view_from_request(request)
    return render(request, "shopping.html", active="shopping", view=view, orders=_orders(request))


@router.get("/shopping/list")
async def shopping_list(request: Request):
    return render(request, "_shopping_list.html", view=await _view_from_request(request))


@router.post("/shopping/check")
async def toggle_check(request: Request, key: str = Form(...), in_fridge: str = Form("0")):
    view = await _view_from_request(request)
    with request.app.state.db.connection() as conn:
        orders_repo.set_in_fridge(conn, view.week_start, key[:200], in_fridge == "1")
        view = build_view(conn, view.week_start, view.selected, request.app.state.clock.now())
    return render(request, "_shopping_list.html", view=view)


@router.post("/shopping/order")
async def mark_ordered(request: Request):
    view = await _view_from_request(request)
    if view.to_buy == 0:
        return render(request, "_shopping_list.html", view=view, headers=toast("Není co objednat.", "error"))
    with request.app.state.db.connection() as conn:
        now = request.app.state.clock.now()
        orders_service.mark_ordered(conn, view.week_start, view.lines, view.export, now)
        view = build_view(conn, view.week_start, view.selected, now)
    return render(
        request, "_shopping_list.html", view=view, orders=_orders(request), history_oob=True,
        headers=toast("Objednávka uložena do historie."),
    )


@router.post("/shopping/orders/{order_id:int}/delete")
def delete_order(request: Request, order_id: int):
    with request.app.state.db.connection() as conn:
        orders_repo.delete_order(conn, order_id)
    return render(request, "_order_history.html", orders=_orders(request))
