"""Weekly planner: grid, slot actions, batch links and the generator.

Every mutation returns the whole week fragment (#week): one change can touch
several slots (leftovers), the protein bars and the fridge budget.
"""

from __future__ import annotations

import json
import logging
import random
from datetime import date
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Request

from ..llm import LLMError
from ..repositories import recipes as recipes_repo
from ..repositories import settings as settings_repo
from ..repositories import slots as slots_repo
from ..schemas import SLOT_TYPES
from ..services import autoplan, batch, planner, printout
from ..web import render, slot_name, toast

logger = logging.getLogger(__name__)
router = APIRouter()


def _today(request: Request) -> date:
    return request.app.state.clock.today()


def _week(request: Request, value: Optional[str]) -> date:
    today = _today(request)
    try:
        return planner.week_start_of(date.fromisoformat(value)) if value else planner.week_start_of(today)
    except ValueError:
        return planner.week_start_of(today)


def _slot_args(day: str, slot_type: str) -> tuple[date, str]:
    if slot_type not in SLOT_TYPES:
        raise HTTPException(404)
    try:
        return date.fromisoformat(day), slot_type
    except ValueError:
        raise HTTPException(404) from None


def _week_response(request: Request, week_start: date, *, headers=None, **extra):
    with request.app.state.db.connection() as conn:
        view = planner.build_week_view(conn, week_start, today=_today(request))
    return render(request, "_week.html", headers=headers, view=view, close_modal=True, **extra)


@router.get("/")
def planner_page(request: Request, week: Optional[str] = None):
    week_start = _week(request, week)
    with request.app.state.db.connection() as conn:
        view = planner.build_week_view(conn, week_start, today=_today(request))
    return render(request, "planner.html", active="planner", view=view)


@router.get("/planner/print")
def print_week(request: Request, week: Optional[str] = None):
    """The week as an A4 portrait list, for printing (Ctrl+P or the button on the page)."""
    week_start = _week(request, week)
    with request.app.state.db.connection() as conn:
        view = planner.build_week_view(conn, week_start, today=_today(request))
        household = settings_repo.load(conn)
    return render(
        request, "print_week.html", view=view,
        days=printout.print_days(view, household.main_slots),
        prep=printout.prep_items(view),
    )


# --- Slot actions --------------------------------------------------------------------------

@router.get("/planner/slot/{day}/{slot_type}")
def slot_sheet(request: Request, day: str, slot_type: str):
    """The meal sheet: everything you can do with one meal, opened by tapping its card."""
    d, st = _slot_args(day, slot_type)
    with request.app.state.db.connection() as conn:
        view = planner.build_week_view(conn, planner.week_start_of(d), today=_today(request))
    v = next((s for dv in view.days if dv.day == d for s in dv.slots if s.slot_type == st), None)
    if v is None:  # slot type not used by this household (e.g. a disabled snack)
        raise HTTPException(404)
    return render(request, "_slot_sheet.html", v=v)


@router.get("/planner/slot/{day}/{slot_type}/swap")
def swap_modal(request: Request, day: str, slot_type: str):
    d, st = _slot_args(day, slot_type)
    with request.app.state.db.connection() as conn:
        state = planner.PlanState.load(conn, planner.week_start_of(d))
        candidates = planner.rank_candidates(state, d, st)
        current = state.recipe_at(d, st)
        leftovers = batch.leftovers_for_confirm(conn, d, st)
    return render(
        request, "_swap_modal.html",
        day=d, slot_type=st, candidates=candidates, current=current, leftovers=leftovers,
    )


@router.post("/planner/slot/{day}/{slot_type}/set")
def set_slot(request: Request, day: str, slot_type: str, recipe_id: int = Form(...)):
    d, st = _slot_args(day, slot_type)
    with request.app.state.db.connection() as conn:
        recipe = recipes_repo.get(conn, recipe_id)
        if recipe is None:
            raise HTTPException(404)
        batch.set_recipe(conn, d, st, recipe_id)
    return _week_response(request, planner.week_start_of(d))


@router.post("/planner/slot/{day}/{slot_type}/clear")
def clear_slot(request: Request, day: str, slot_type: str):
    d, st = _slot_args(day, slot_type)
    with request.app.state.db.connection() as conn:
        slot = slots_repo.get(conn, d, st)
        if slot:
            batch.clear_slot(conn, slot)
    return _week_response(request, planner.week_start_of(d))


def _slot_recipe(conn, day: date, slot_type: str):
    slot = slots_repo.get(conn, day, slot_type)
    recipe = recipes_repo.get(conn, slot.recipe_id) if slot and slot.recipe_id else None
    if recipe is None:
        raise HTTPException(404)
    return slot, recipe


@router.post("/planner/slot/{day}/{slot_type}/rate")
def rate_slot_recipe(request: Request, day: str, slot_type: str, rating: int = Form(...)):
    d, st = _slot_args(day, slot_type)
    if not 1 <= rating <= 5:
        raise HTTPException(422)
    with request.app.state.db.connection() as conn:
        _slot, recipe = _slot_recipe(conn, d, st)
        recipes_repo.set_rating(conn, recipe.id, rating)
    return _week_response(request, planner.week_start_of(d), headers=toast(f"Hodnocení {rating}/5 uloženo."))


@router.post("/planner/slot/{day}/{slot_type}/favorite")
def favorite_slot_recipe(request: Request, day: str, slot_type: str):
    d, st = _slot_args(day, slot_type)
    with request.app.state.db.connection() as conn:
        _slot, recipe = _slot_recipe(conn, d, st)
        recipes_repo.set_favorite(conn, recipe.id, not recipe.is_favorite)
    message = "Odebráno z oblíbených." if recipe.is_favorite else "Přidáno do oblíbených."
    return _week_response(request, planner.week_start_of(d), headers=toast(message))


@router.post("/planner/slot/{day}/{slot_type}/hide")
def hide_slot_recipe(request: Request, day: str, slot_type: str):
    """'Nechceme': never plan this recipe again and empty this slot (its leftovers too)."""
    d, st = _slot_args(day, slot_type)
    with request.app.state.db.connection() as conn:
        slot, recipe = _slot_recipe(conn, d, st)
        recipes_repo.set_hidden(conn, recipe.id, True)
        batch.clear_slot(conn, slot)
    message = f"„{recipe.title}“ už se nebude plánovat. Vrátit ho jde v Kuchařce (filtr Skryté)."
    return _week_response(request, planner.week_start_of(d), headers=toast(message))


@router.get("/planner/slot/{day}/{slot_type}/leftover")
def leftover_modal(request: Request, day: str, slot_type: str):
    d, st = _slot_args(day, slot_type)
    with request.app.state.db.connection() as conn:
        household = settings_repo.load(conn)
        max_days = household.leftover_max_days
        sources = batch.eligible_sources(conn, d, st, max_days, household.main_slots)
        leftovers = batch.leftovers_for_confirm(conn, d, st)
    return render(
        request, "_leftover_modal.html",
        day=d, slot_type=st, sources=sources, max_days=max_days, leftovers=leftovers,
    )


@router.post("/planner/slot/{day}/{slot_type}/leftover")
def link_leftover(request: Request, day: str, slot_type: str, source_slot_id: int = Form(...)):
    d, st = _slot_args(day, slot_type)
    with request.app.state.db.connection() as conn:
        household = settings_repo.load(conn)
        try:
            batch.link_leftover(conn, source_slot_id, d, st, household.leftover_max_days, household.main_slots)
        except ValueError as exc:
            return _week_response(request, planner.week_start_of(d), headers=toast(str(exc), "error"))
    return _week_response(request, planner.week_start_of(d))


async def _ai_fill(request: Request, day: date, slot_type: str, hint: str = "") -> str:
    """Ask the AI for a recipe, store it as a draft and put it in the slot."""
    return await autoplan.fill_slot_with_ai(request.app.state.db, request.app.state.llm, day, slot_type, hint)


@router.post("/planner/slot/{day}/{slot_type}/ai")
async def ai_slot(request: Request, day: str, slot_type: str, hint: str = Form("")):
    d, st = _slot_args(day, slot_type)
    try:
        title = await _ai_fill(request, d, st, hint.strip())
    except LLMError as exc:
        return _week_response(request, planner.week_start_of(d), headers=toast(str(exc), "error"))
    return _week_response(request, planner.week_start_of(d), headers=toast(f"AI navrhla: {title}"))


# --- Whole week ------------------------------------------------------------------------------

def _encode_queue(queue) -> str:
    return ",".join(f"{d.isoformat()}|{st}" for d, st in queue)


def _decode_queue(raw: str) -> list[tuple[date, str]]:
    result = []
    for item in filter(None, raw.split(",")):
        day, _, slot_type = item.partition("|")
        try:
            result.append(_slot_args(day, slot_type))
        except HTTPException:
            continue
    return result


@router.post("/planner/generate")
def generate_week(request: Request, week: str = Form(...)):
    week_start = _week(request, week)
    llm = request.app.state.llm
    with request.app.state.db.connection() as conn:
        state = planner.PlanState.load(conn, week_start, rng=random.Random())
        result = planner.generate(state, week_start, ai_enabled=llm is not None)
        planner.persist_placements(conn, result.placed)
    notes = [f"{slot_name(d, st)}: {reason}" for d, st, reason in result.unfilled]
    if result.ai_queue:
        return _week_response(
            request, week_start,
            ai_step={"queue": _encode_queue(result.ai_queue), "notes": json.dumps(notes),
                     "done": 0, "total": len(result.ai_queue), "next": slot_name(*result.ai_queue[0])},
        )
    message = f"Doplněno {len(result.placed)} jídel, z toho {result.leftovers}× zbytky."
    return _week_response(request, week_start, notes=notes, headers=toast(message))


@router.post("/planner/generate/ai-step")
async def generate_ai_step(
    request: Request,
    week: str = Form(...),
    queue: str = Form(""),
    notes: str = Form("[]"),
    done: int = Form(0),
    total: int = Form(0),
):
    """One AI slot per request, so the page can show progress between calls."""
    week_start = _week(request, week)
    pending = _decode_queue(queue)
    try:
        collected = [str(n) for n in json.loads(notes)][:50]
    except ValueError:
        collected = []

    if pending:
        day, slot_type = pending.pop(0)
        with request.app.state.db.connection() as conn:
            still_empty = slots_repo.get(conn, day, slot_type) is None
        if still_empty:
            try:
                await _ai_fill(request, day, slot_type)
            except LLMError as exc:
                collected.append(f"{slot_name(day, slot_type)}: {exc}")
        done += 1

    if pending:
        return _week_response(
            request, week_start,
            ai_step={"queue": _encode_queue(pending), "notes": json.dumps(collected),
                     "done": done, "total": total, "next": slot_name(*pending[0])},
        )
    return _week_response(request, week_start, notes=collected, headers=toast("Týden je naplánovaný."))


@router.post("/planner/clear-week")
def clear_week(request: Request, week: str = Form(...)):
    week_start = _week(request, week)
    with request.app.state.db.connection() as conn:
        for day in planner.week_dates(week_start):
            for slot_type in SLOT_TYPES:
                slot = slots_repo.get(conn, day, slot_type)  # re-read: leftovers vanish with sources
                if slot:
                    batch.clear_slot(conn, slot)
    return _week_response(request, week_start, headers=toast("Týden je vyčištěný."))
