"""UI foundation: theme bridge, app shell, CSP-friendly markup, semantic colours only."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.icons import ICONS, icon
from app.main import create_app

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"
STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
PAGES = ["/", "/planner/print", "/cookbook", "/cookbook/new", "/cookbook/1", "/cookbook/1/edit", "/shopping", "/settings"]


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path))) as c:
        yield c


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts: list[dict] = []
        self.in_head = False
        self.head_order: list[str] = []
        self.inline_handlers: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "head":
            self.in_head = True
        if tag == "script":
            self.scripts.append(a)
        if self.in_head and tag in ("script", "link"):
            self.head_order.append(a.get("src") or a.get("href") or "")
        for name, _ in attrs:
            if name.startswith("on"):
                self.inline_handlers.append(f"<{tag} {name}>")

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False


@pytest.mark.parametrize("page", PAGES)
def test_no_inline_scripts_or_handlers(client, page):
    parser = _Scripts()
    parser.feed(client.get(page).text)
    assert all(s.get("src") for s in parser.scripts), "inline <script> would be blocked by the CSP"
    assert parser.inline_handlers == []


def test_theme_script_runs_before_first_paint(client):
    parser = _Scripts()
    parser.feed(client.get("/").text)
    theme = next(s for s in parser.scripts if "theme.js" in s["src"])
    assert "defer" not in theme and "async" not in theme  # synchronous: no flash of the wrong theme
    order = parser.head_order
    assert order.index(next(x for x in order if "theme.js" in x)) < order.index(next(x for x in order if "app.css" in x))
    for name in ("app.js", "htmx.min.js"):
        assert "defer" in next(s for s in parser.scripts if name in s["src"])


def test_static_theme_script_served(client):
    js = client.get("/static/theme.js")
    assert js.status_code == 200 and "mpTheme" in js.text and "--primary-color" in js.text


@pytest.mark.parametrize("page, active", [("/", "Plánovač"), ("/cookbook", "Kuchařka"), ("/shopping", "Nákup"),
                                          ("/settings", "Nastavení")])
def test_shell_has_top_and_bottom_navigation(client, page, active):
    html = client.get(page).text
    assert html.count('class="nav-tab') == 4 and html.count('class="bottom-tab ') == 4
    current = re.findall(r'aria-current="page">(?:\s*<span[^>]*>)?\s*<svg.*?</svg>(?:</span>)?\s*([^<]+?)\s*<', html, re.S)
    assert current == [active, active]
    assert "<h1" not in html.split("<main")[0]  # no duplicate app title above the content


def test_appearance_choices_on_settings(client):
    html = client.get("/settings").text
    assert html.count("data-theme-choice=") == 3
    for choice in ("auto", "light", "dark"):
        assert f'data-theme-choice="{choice}"' in html


RAW_PALETTE = re.compile(
    r"(?<![\w-])(?:[a-z]+:)*(?:bg|text|border|ring|divide|from|to|fill|stroke)-"
    r"(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|"
    r"indigo|violet|purple|fuchsia|pink|rose|white)(?:-\d{2,3})?(?:/\d+)?(?![\w-])"
)


@pytest.mark.parametrize("path", sorted(TEMPLATES.glob("*.html")) + [STATIC / "app.js"], ids=lambda p: p.name)
def test_only_semantic_colours(path):
    """Colours must come from the theme (so dark mode and HA themes work), never fixed palettes."""
    text = path.read_text(encoding="utf-8")
    if path.name == "app.js":  # error toast text is white on the error colour in both themes
        text = text.replace("text-white", "")
    assert RAW_PALETTE.findall(text) == []


def test_icon_helper():
    svg = icon("planner", 'size-5" onload="x')
    assert svg.startswith("<svg") and 'fill="currentColor"' in svg and 'aria-hidden="true"' in svg
    assert '" onload="' not in svg  # class is escaped
    assert all(re.fullmatch(r"[MmLlHhVvCcSsQqTtAaZz0-9 .,\-]+", d) for d in ICONS.values())
    with pytest.raises(KeyError):
        icon("does-not-exist")


# --- Pages redesign (0.7.0) ----------------------------------------------------------------------

def test_steps_filter_numbers_headings_and_paragraphs():
    from app.web import steps
    out = steps("Na těsto:\n1. Smíchejte mouku.\n\n2) Nechte 30 min odpočinout.\nPodávejte teplé.")
    assert out == [
        {"number": None, "text": "Na těsto:", "heading": True},
        {"number": 1, "text": "Smíchejte mouku.", "heading": False},
        {"number": 2, "text": "Nechte 30 min odpočinout.", "heading": False},
        {"number": None, "text": "Podávejte teplé.", "heading": False},
    ]
    assert steps("") == [] and steps(None) == []


def test_recipe_detail_numbered_steps_and_actions(client):
    html = client.get("/cookbook/1").text
    assert 'rounded-full bg-primary/14' in html  # numbered step markers
    assert "Smazat recept" in html and "Upravit" in html
    assert html.count('hx-post="/cookbook/1/favorite"') == 1  # star next to the title


def test_cookbook_search_filters_and_type_chips(client):
    html = client.get("/cookbook").text
    assert 'name="q"' in html and "Filtry" in html
    assert html.count('type="radio" name="meal_type"') == 5  # Vše + 4 meal types
    filtered = client.get("/cookbook?meal_type=snack&favorites=on").text
    assert "Filtry (1)" in filtered and 'value="snack" class="sr-only" checked' in filtered


def test_shopping_days_as_chips_and_export_on_top(client):
    html = client.get("/shopping").text
    assert html.count('name="days"') == 7
    assert ">doma<" not in html
