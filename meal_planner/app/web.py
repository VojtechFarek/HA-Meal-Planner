"""Shared Jinja2 setup. Every template gets ``base`` (the ingress prefix)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import jinja2
from starlette.requests import Request
from starlette.responses import HTMLResponse
from starlette.templating import Jinja2Templates

from . import __version__

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

TABS = (
    ("planner", "Plánovač", "/"),
    ("cookbook", "Kuchařka", "/cookbook"),
    ("shopping", "Nákup", "/shopping"),
    ("settings", "Nastavení", "/settings"),
)


def _common_context(request: Request) -> dict[str, Any]:
    return {
        "base": request.scope.get("root_path", "").rstrip("/"),
        "tabs": TABS,
        "version": __version__,
    }


_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(APP_DIR / "templates"),
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
)
templates = Jinja2Templates(env=_env, context_processors=[_common_context])


def render(request: Request, name: str, **context: Any) -> HTMLResponse:
    return templates.TemplateResponse(request, name, context)
