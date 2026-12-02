"""Shared Jinja2 setup. Every template gets ``base`` (the ingress prefix) and
the Czech labels for the domain enums."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Optional

import jinja2
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response
from starlette.templating import Jinja2Templates

from . import __version__
from .icons import icon
from .schemas import INGREDIENT_CATEGORIES, MAIN_PROTEINS, MEAL_TYPES, SLOT_TYPES, UNITS

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

TABS = (  # key, label, path, icon
    ("planner", "Plánovač", "/", "planner"),
    ("cookbook", "Kuchařka", "/cookbook", "cookbook"),
    ("shopping", "Nákup", "/shopping", "shopping"),
    ("settings", "Nastavení", "/settings", "settings"),
)

MEAL_TYPE_LABELS = {"breakfast": "Snídaně", "main": "Hlavní jídlo", "snack": "Svačina", "light": "Lehká večeře"}
SLOT_LABELS = {
    "breakfast": "Snídaně",
    "snack_am": "Svačina",
    "lunch": "Oběd",
    "snack_pm": "Svačina",
    "dinner": "Večeře",
}
SLOT_LABELS_LONG = {
    "breakfast": "snídaně",
    "snack_am": "dopolední svačina",
    "lunch": "oběd",
    "snack_pm": "odpolední svačina",
    "dinner": "večeře",
}
MAIN_PROTEIN_LABELS = {
    "kure": "Kuřecí",
    "kruta": "Krůtí",
    "hovezi": "Hovězí",
    "veprove": "Vepřové",
    "ryba": "Ryba",
    "vejce": "Vejce",
    "mlecne": "Mléčné",
    "lusteniny": "Luštěniny",
    "rostlinne": "Rostlinné",
    "jine": "Jiné",
}
PROTEIN_ICONS = {
    "kure": "🐔",
    "kruta": "🦃",
    "hovezi": "🐄",
    "veprove": "🐖",
    "ryba": "🐟",
    "vejce": "🥚",
    "mlecne": "🧀",
    "lusteniny": "🫘",
    "rostlinne": "🌱",
    "jine": "🍽️",
}
CATEGORY_LABELS = {
    "maso_ryby": "Maso a ryby",
    "mlecne_vejce": "Mléčné výrobky a vejce",
    "zelenina_ovoce": "Zelenina a ovoce",
    "pecivo": "Pečivo",
    "trvanlive": "Trvanlivé",
    "mrazene": "Mražené",
    "ostatni": "Ostatní",
}
DAY_NAMES = ("Po", "Út", "St", "Čt", "Pá", "So", "Ne")
DAY_NAMES_LONG = ("Pondělí", "Úterý", "Středa", "Čtvrtek", "Pátek", "Sobota", "Neděle")


def num(value: Optional[float], decimals: int = 1) -> str:
    """Czech number: 42.5 -> '42,5', 40.0 -> '40'."""
    if value is None:
        return ""
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".") if decimals else f"{value:.0f}"
    return text.replace(".", ",")


def cz_date(day: date) -> str:
    return f"{day.day}. {day.month}."


def day_name(day: date, long: bool = False) -> str:
    return (DAY_NAMES_LONG if long else DAY_NAMES)[day.weekday()]


def slot_name(day: date, slot_type: str) -> str:
    """e.g. 'Út 2. 6. oběd'"""
    return f"{day_name(day)} {cz_date(day)} {SLOT_LABELS_LONG[slot_type]}"


def _common_context(request: Request) -> dict[str, Any]:
    return {
        "base": request.scope.get("root_path", "").rstrip("/"),
        "tabs": TABS,
        "version": __version__,
        "ai_enabled": getattr(request.app.state, "llm", None) is not None,
    }


_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(APP_DIR / "templates"),
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
)
_STEP = re.compile(r"^\s*(\d{1,2})[.)]\s+(.*)$")


def steps(instructions: str) -> list[dict]:
    """Split recipe instructions into display steps: numbered lines ("1. …") get their number,
    lines ending with ":" are section headings, anything else is a plain paragraph."""
    result = []
    for line in (instructions or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = _STEP.match(line)
        if m:
            result.append({"number": int(m.group(1)), "text": m.group(2), "heading": False})
        else:
            result.append({"number": None, "text": line, "heading": line.endswith(":") and len(line) <= 80})
    return result


_env.filters.update(num=num, cz_date=cz_date, day_name=day_name, steps=steps)
_env.globals.update(
    MEAL_TYPES=MEAL_TYPES,
    SLOT_TYPES=SLOT_TYPES,
    UNITS=UNITS,
    INGREDIENT_CATEGORIES=INGREDIENT_CATEGORIES,
    MAIN_PROTEINS=MAIN_PROTEINS,
    MEAL_TYPE_LABELS=MEAL_TYPE_LABELS,
    SLOT_LABELS=SLOT_LABELS,
    SLOT_LABELS_LONG=SLOT_LABELS_LONG,
    MAIN_PROTEIN_LABELS=MAIN_PROTEIN_LABELS,
    PROTEIN_ICONS=PROTEIN_ICONS,
    DAY_NAMES_LONG=DAY_NAMES_LONG,
    CATEGORY_LABELS=CATEGORY_LABELS,
    slot_name=slot_name,
    icon=icon,
)
templates = Jinja2Templates(env=_env, context_processors=[_common_context])


def render(request: Request, name: str, *, headers: Optional[dict] = None, **context: Any) -> HTMLResponse:
    response = templates.TemplateResponse(request, name, context)
    if headers:
        response.headers.update(headers)
    return response


def base_path(request: Request) -> str:
    return request.scope.get("root_path", "").rstrip("/")


def toast(message: str, kind: str = "ok") -> dict[str, str]:
    """HX-Trigger header that shows a toast (app.js). ASCII-escaped JSON: headers are latin-1."""
    return {"HX-Trigger": json.dumps({"toast": {"message": message, "kind": kind}})}


def hx_redirect(request: Request, path: str) -> Response:
    return Response(status_code=200, headers={"HX-Redirect": base_path(request) + path})
