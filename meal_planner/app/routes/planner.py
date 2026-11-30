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
from ..services import batch, planner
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


# --- Slot actions --------------------------------------------------------------------------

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
    llm = request.app.state.llm
    if llm is None:
        raise LLMError("AI je vypnutá (chybí API klíč).")
    db = request.app.state.db
    with db.connection() as conn:
        state = planner.PlanState.load(conn, planner.week_start_of(day))
        req = planner.build_ai_request(state, day, slot_type, hint=hint, avoid_titles=recipes_repo.titles(conn))
    draft = await llm.generate_recipe(req)  # no DB connection held while waiting
    with db.connection() as conn:
        recipe_id = recipes_repo.create(conn, draft, status="draft", source="ai")
        batch.set_recipe(conn, day, slot_type, recipe_id)
    return draft.title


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
