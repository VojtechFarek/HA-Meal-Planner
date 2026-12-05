"""Preferences tab (SPEC §7.8). Each section saves on its own and re-renders itself."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response
from pydantic import ValidationError

from ..repositories import persons as persons_repo
from ..repositories import settings as settings_repo
from ..repositories import staples as staples_repo
from ..ha.client import HAError
from ..schemas import INGREDIENT_CATEGORIES, NOTIFY_SERVICE_RE, SLOT_TYPES, HouseholdSettings, Person
from ..services.autoplan import send_notification
from ..services import nutrition
from ..web import render, toast

router = APIRouter()

SAVED = toast("Uloženo.")


def _ai_info(request: Request):
    llm = request.app.state.llm
    return {"provider": llm.provider_label, "model": llm.model} if llm else None


def protein_plan(household: HouseholdSettings, persons: list[Person]) -> list[tuple[str, list[tuple[str, float]]]]:
    """Grams of protein each person should get from each meal (what the shares mean)."""
    shares = household.effective_slot_protein_share
    rows = []
    for slot_type in SLOT_TYPES:
        per_serving = nutrition.slot_reference_target(persons, shares, slot_type)
        rows.append((slot_type, [(p.name, per_serving * p.portion_factor) for p in persons]))
    return rows


def _context(conn) -> dict[str, Any]:
    household = settings_repo.load(conn)
    persons = persons_repo.list_persons(conn)
    return {
        "household": household,
        "persons": persons,
        "protein_plan": protein_plan(household, persons),
        "brands": staples_repo.list_brands(conn),
        "staples": staples_repo.list_staples(conn),
        "errors": [],
    }


@router.get("/settings")
def settings_page(request: Request):
    with request.app.state.db.connection() as conn:
        ctx = _context(conn)
    return render(request, "settings.html", active="settings", ai_info=_ai_info(request), **ctx)


def _section(request: Request, template: str, *, errors=None, headers=None):
    with request.app.state.db.connection() as conn:
        ctx = _context(conn)
    ctx["errors"] = errors or []
    if errors:
        headers = toast("Nastavení se neuložilo.", "error")
    return render(request, template, headers=headers, **ctx)


def _update_settings(request: Request, updates: dict[str, Any]) -> list[str]:
    """Validate and store. Returns Czech errors (nothing is stored on error)."""
    with request.app.state.db.connection() as conn:
        current = settings_repo.load(conn)
        try:
            household = HouseholdSettings.model_validate({**current.model_dump(), **updates})
        except ValidationError as exc:
            return [_settings_error(exc)]
        settings_repo.save(conn, household)
    return []


def _settings_error(exc: ValidationError) -> str:
    text = str(exc)
    if "slot_protein_share" in text and "add up" in text:
        return "Podíly bílkovin musí dát dohromady 100 %."
    if "notify_service" in text:
        return "Služba pro upozornění musí vypadat jako notify.mobile_app_telefon."
    return "Některá hodnota je mimo povolený rozsah, nic se neuložilo."


def _num(value: Any) -> Any:
    raw = str(value or "").strip().replace(",", ".")
    return raw if raw else None


# --- Persons -----------------------------------------------------------------------------------

@router.post("/settings/persons")
async def save_persons(request: Request):
    form = await request.form()
    errors = []
    with request.app.state.db.connection() as conn:
        updated = []
        for person in persons_repo.list_persons(conn):
            prefix = f"person_{person.id}_"
            try:
                updated.append(Person(
                    id=person.id,
                    name=form.get(prefix + "name") or "",
                    daily_protein_target_g=_num(form.get(prefix + "target")),
                    portion_factor=_num(form.get(prefix + "factor")),
                ))
            except ValidationError:
                errors.append(f"{person.name}: zkontrolujte jméno, cíl (1–500 g) a porci (0,1–5).")
        if not errors:
            for person in updated:
                persons_repo.update_person(conn, person)
    return _section(request, "_persons_settings.html", errors=errors, headers=SAVED)


# --- Cooking & taste -------------------------------------------------------------------------------

def _weekdays(values) -> list[int]:
    return [int(v) for v in values if str(v).isdigit()]


@router.post("/settings/cooking")
async def save_cooking(request: Request):
    form = await request.form()
    errors = _update_settings(request, {
        "cooking_days": _weekdays(form.getlist("cooking_days")),
        "work_days": _weekdays(form.getlist("work_days")),
        "portable_breakfast_on_work_days": form.get("portable_breakfast_on_work_days") == "on",
        "dinner_style": form.get("dinner_style") or "main",
        "quick_meal_max_mins": _num(form.get("quick_meal_max_mins")),
        "batch_max_leftovers": _num(form.get("batch_max_leftovers")),
        "leftover_max_days": _num(form.get("leftover_max_days")),
        "food_style": form.get("food_style") or "",
        "disliked_ingredients": [x for x in (form.get("disliked_ingredients") or "").split(",") if x.strip()],
    })
    return _section(request, "_cooking_settings.html", errors=errors, headers=SAVED)


# --- Planning rules ------------------------------------------------------------------------------

@router.post("/settings/planning")
async def save_planning(request: Request):
    form = await request.form()
    try:
        shares = None  # automatic, follows the dinner style
        if form.get("share_manual") == "on":
            shares = {s: float(_num(form.get(f"share_{s}")) or 0) / 100 for s in SLOT_TYPES}
        warn_days = {c: _num(form.get(f"warn_{c}")) for c in INGREDIENT_CATEGORIES}
    except ValueError:
        return _section(request, "_planning_settings.html", errors=["Zadejte čísla."])
    errors = _update_settings(request, {
        "fridge_max_fresh_meat_per_week": _num(form.get("fridge_max_fresh_meat_per_week")),
        "no_repeat_days": _num(form.get("no_repeat_days")),
        "new_ai_recipes_per_week": _num(form.get("new_ai_recipes_per_week")),
        "slot_protein_share": shares,
        "order_warning_days": warn_days,
        # Missing (an older open page) or empty: keep the stored value.
        **({"small_meal_run_days": run} if (run := _num(form.get("small_meal_run_days"))) is not None else {}),
    })
    return _section(request, "_planning_settings.html", errors=errors, headers=SAVED)


# --- Auto-plan -------------------------------------------------------------------------------

@router.post("/settings/autoplan")
async def save_autoplan(request: Request):
    form = await request.form()
    errors = _update_settings(request, {
        "auto_plan_enabled": form.get("auto_plan_enabled") == "on",
        "auto_plan_weekday": _num(form.get("auto_plan_weekday")),
        "auto_plan_hour": _num(form.get("auto_plan_hour")),
        "notify_service": (form.get("notify_service") or "").strip(),
    })
    return _section(request, "_autoplan_settings.html", errors=errors, headers=SAVED)


@router.post("/settings/notify-test")
async def notify_test(request: Request, notify_service: str = Form("")):
    service = notify_service.strip()
    if not NOTIFY_SERVICE_RE.match(service):
        return Response(headers=toast("Zadejte službu ve tvaru notify.mobile_app_telefon.", "error"))
    sync = request.app.state.ha_sync
    url = (sync.ingress_url or "") if sync else ""
    try:
        await send_notification(
            request.app.state.ha_client, service, "Jídelníček", "Zkušební upozornění: funguje to.", url
        )
    except (HAError, ValueError) as exc:
        return Response(headers=toast(f"Upozornění se nepodařilo poslat ({exc}).", "error"))
    return Response(headers=toast("Upozornění odesláno. Přišlo do mobilu?"))


# --- Brands ----------------------------------------------------------------------------------------

@router.post("/settings/brands")
def save_brand(
    request: Request,
    ingredient_name: str = Form(""),
    preferred_product: str = Form(""),
    note: str = Form(""),
):
    if not ingredient_name.strip() or not preferred_product.strip():
        return _section(request, "_brands_settings.html", errors=["Vyplňte surovinu i výrobek."])
    with request.app.state.db.connection() as conn:
        staples_repo.upsert_brand(conn, ingredient_name[:80], preferred_product[:120], note[:200])
    return _section(request, "_brands_settings.html", headers=SAVED)


@router.post("/settings/brands/{brand_id:int}/delete")
def delete_brand(request: Request, brand_id: int):
    with request.app.state.db.connection() as conn:
        staples_repo.delete_brand(conn, brand_id)
    return _section(request, "_brands_settings.html")


# --- Staples -------------------------------------------------------------------------------------

@router.post("/settings/staples")
def add_staple(request: Request, name: str = Form("")):
    if not name.strip():
        return _section(request, "_staples_settings.html")
    with request.app.state.db.connection() as conn:
        for part in name.split(","):
            if part.strip():
                staples_repo.add_staple(conn, part[:60])
    return _section(request, "_staples_settings.html")


@router.post("/settings/staples/delete")
def remove_staple(request: Request, name: str = Form(...)):
    with request.app.state.db.connection() as conn:
        staples_repo.remove_staple(conn, name)
    return _section(request, "_staples_settings.html")
