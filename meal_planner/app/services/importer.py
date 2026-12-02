"""Import a recipe from pasted text or a web page (schema.org JSON-LD preferred).

Fetching a user-supplied URL from inside the add-on is an SSRF risk, so:
- only http(s), no credentials in the URL, a few well-known internal names refused,
- every hostname must resolve only to public addresses, checked again for each redirect,
- after connecting, the actual peer address is checked too (DNS rebinding),
- 10 s timeout, 2 MB limit, at most 3 redirects, nothing but GET.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional
from urllib.parse import urljoin, urlsplit

import httpx

if TYPE_CHECKING:
    from ..schemas import RecipeIn

MAX_BYTES = 2 * 1024 * 1024
MAX_CHARS = 30_000
MAX_REDIRECTS = 3
TIMEOUT_S = 10.0
BLOCKED_HOSTS = {"localhost", "supervisor", "homeassistant", "hassio", "core"}
BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa")
USER_AGENT = "Mozilla/5.0 (compatible; Jidelnicek-recipe-import/1.0)"

Resolver = Callable[[str, int], Awaitable[list[str]]]


class ImportFailed(ValueError):
    """Czech message, safe to show."""


# --- URL safety -----------------------------------------------------------------------------

async def default_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def check_url(url: str, resolver: Resolver = default_resolver) -> str:
    """Validate a URL and its DNS. Returns the normalized URL or raises ImportFailed."""
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ImportFailed("Zadejte celý odkaz začínající https://")
    if parts.username or parts.password:
        raise ImportFailed("Odkaz nesmí obsahovat jméno ani heslo.")
    host = parts.hostname.lower().rstrip(".")
    if host in BLOCKED_HOSTS or host.endswith(BLOCKED_SUFFIXES) or "." not in host and ":" not in host:
        raise ImportFailed("Z tohoto odkazu recept stahovat nejde (jen veřejné weby).")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise ImportFailed("Odkaz má neplatný port.") from None
    try:
        addresses = await resolver(host, port)
    except OSError:
        raise ImportFailed("Web se nepodařilo najít. Zkontrolujte odkaz.") from None
    if not addresses or not all(_is_public(a) for a in addresses):
        raise ImportFailed("Z tohoto odkazu recept stahovat nejde (jen veřejné weby).")
    return url


def _peer_is_public(response: httpx.Response) -> bool:
    """The address actually connected to (None in tests with a mocked transport)."""
    stream = response.extensions.get("network_stream")
    if stream is None:
        return True
    peer = stream.get_extra_info("server_addr")
    return not peer or _is_public(str(peer[0]))


async def fetch_page(http: httpx.AsyncClient, url: str, resolver: Resolver = default_resolver) -> str:
    """GET a page with the safety rules above. Returns decoded text."""
    for _ in range(MAX_REDIRECTS + 1):
        url = await check_url(url, resolver)
        try:
            async with http.stream(
                "GET", url, timeout=TIMEOUT_S, follow_redirects=False,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain"},
            ) as resp:
                if not _peer_is_public(resp):
                    raise ImportFailed("Z tohoto odkazu recept stahovat nejde (jen veřejné weby).")
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise ImportFailed("Stránka přesměrovává na neznámou adresu.")
                    url = urljoin(url, location)
                    continue
                if resp.status_code != 200:
                    raise ImportFailed(f"Stránku se nepodařilo stáhnout (chyba {resp.status_code}).")
                content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if content_type and not (content_type.startswith("text/") or "html" in content_type
                                         or content_type.endswith("json")):
                    raise ImportFailed("Odkaz nevede na webovou stránku s receptem.")
                length = resp.headers.get("content-length", "")
                if length.isdigit() and int(length) > MAX_BYTES:
                    raise ImportFailed("Stránka je příliš velká.")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise ImportFailed("Stránka je příliš velká.")
                return bytes(body).decode(resp.encoding or "utf-8", errors="replace")
        except httpx.TimeoutException:
            raise ImportFailed("Web neodpověděl včas.") from None
        except httpx.HTTPError:
            raise ImportFailed("Stránku se nepodařilo stáhnout.") from None
    raise ImportFailed("Stránka přesměrovává příliš často.")


# --- Page -> recipe text -----------------------------------------------------------------------

class _PageParser(HTMLParser):
    """Collects JSON-LD blocks and the visible text (no scripts, styles, navigation)."""

    SKIP = {"script", "style", "noscript", "nav", "header", "footer", "aside", "svg", "form", "button"}
    BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr", "section", "article", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.json_ld: list[str] = []
        self.text: list[str] = []
        self._skip_depth = 0
        self._in_ld = False
        self._ld_buffer: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and (attrs.get("type") or "").lower() == "application/ld+json":
            self._in_ld = True
            self._ld_buffer = []
            return
        if tag in self.SKIP:
            self._skip_depth += 1
        elif tag in self.BLOCK:
            self.text.append("\n")

    def handle_endtag(self, tag):
        if self._in_ld and tag == "script":
            self._in_ld = False
            self.json_ld.append("".join(self._ld_buffer))
            return
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self.BLOCK:
            self.text.append("\n")

    def handle_data(self, data):
        if self._in_ld:
            self._ld_buffer.append(data)
        elif not self._skip_depth:
            self.text.append(data)


def _find_recipe(node: Any) -> Optional[dict]:
    if isinstance(node, list):
        for item in node:
            found = _find_recipe(item)
            if found:
                return found
    elif isinstance(node, dict):
        kind = node.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "Recipe" in kinds:
            return node
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in node:
                found = _find_recipe(node[key])
                if found:
                    return found
    return None


def _steps(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    steps: list[str] = []
    if isinstance(value, list):
        for item in value:
            steps.extend(_steps(item))
    elif isinstance(value, dict):
        if "itemListElement" in value:  # HowToSection
            if value.get("name"):
                steps.append(f"{value['name']}:")
            steps.extend(_steps(value["itemListElement"]))
        elif value.get("text"):
            steps.append(str(value["text"]))
    return steps


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


# --- Source recipe ------------------------------------------------------------------------------

@dataclass
class SourceRecipe:
    """What the source itself says. Structured fields come from schema.org JSON-LD or from
    headings in pasted text; `text` is the unstructured fallback."""

    title: str = ""
    yield_text: str = ""
    servings: Optional[int] = None
    prep_mins: Optional[int] = None
    cook_mins: Optional[int] = None
    total_mins: Optional[int] = None
    ingredient_lines: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)  # section headings end with ":"
    description: str = ""
    text: str = ""

    @property
    def structured(self) -> bool:
        return bool(self.ingredient_lines or self.steps)

    def prompt_text(self) -> str:
        if not self.structured:
            return self.text[:MAX_CHARS]
        lines = []
        if self.title:
            lines.append(f"Název: {self.title}")
        if self.yield_text:
            lines.append(f"Porce: {self.yield_text}")
        for label, value in (("Čas přípravy", self.prep_mins), ("Čas vaření", self.cook_mins),
                             ("Celkový čas", self.total_mins)):
            if value:
                lines.append(f"{label}: {value} min")
        if self.ingredient_lines:
            lines.append("Suroviny:")
            lines.extend(f"- {line}" for line in self.ingredient_lines)
        if self.steps:
            lines.append("Postup:")
            lines.extend(number_steps(self.steps).splitlines())
        if self.description:
            lines.append("Popis: " + self.description)
        return "\n".join(lines)[:MAX_CHARS]


def _is_heading(line: str) -> bool:
    return line.rstrip().endswith(":")


def number_steps(steps: list[str]) -> str:
    """'1. …' per step; section headings (ending with ':') stay unnumbered."""
    out, n = [], 0
    for step in steps:
        step = step.strip()
        if not step:
            continue
        if _is_heading(step):
            out.append(step)
        else:
            n += 1
            out.append(f"{n}. {step}")
    return "\n".join(out)


_ISO_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?)?$", re.I)


def iso_minutes(value: Any) -> Optional[int]:
    """'PT1H30M' -> 90. None when missing or not an ISO-8601 duration."""
    match = _ISO_DURATION.match(_clean(value)) if value else None
    if not match or not any(match.groups()):
        return None
    days, hours, minutes = (int(g) if g else 0 for g in match.groups())
    return days * 1440 + hours * 60 + minutes


def servings_from(text: str) -> Optional[int]:
    match = re.search(r"\d+", text or "")
    if not match:
        return None
    value = int(match.group())
    return value if 1 <= value <= 12 else None


def source_from_json_ld(blocks: list[str]) -> Optional[SourceRecipe]:
    for block in blocks:
        try:
            data = json.loads(block)
        except ValueError:
            continue
        recipe = _find_recipe(data)
        if not recipe:
            continue
        yield_ = recipe.get("recipeYield")
        yield_text = _clean(yield_[0] if isinstance(yield_, list) and yield_ else yield_ or "")
        ingredients = recipe.get("recipeIngredient") or recipe.get("ingredients") or []
        if isinstance(ingredients, str):
            ingredients = [ingredients]
        return SourceRecipe(
            title=_clean(recipe.get("name", "")),
            yield_text=yield_text,
            servings=servings_from(yield_text),
            prep_mins=iso_minutes(recipe.get("prepTime")),
            cook_mins=iso_minutes(recipe.get("cookTime")),
            total_mins=iso_minutes(recipe.get("totalTime")),
            ingredient_lines=[_clean(i) for i in ingredients if _clean(i)],
            steps=[_clean(s) for s in _steps(recipe.get("recipeInstructions")) if _clean(s)],
            description=_clean(recipe.get("description", "")),
        )
    return None


def recipe_from_json_ld(blocks: list[str]) -> Optional[str]:
    source = source_from_json_ld(blocks)
    return source.prompt_text() if source else None


_ING_HEAD = re.compile(r"^(suroviny|ingredience|přísady|potřebujeme|budeme potřebovat|ingredients)\b[^.]{0,40}:?$", re.I)
_STEP_HEAD = re.compile(r"^(postup|příprava|návod|instructions|method|directions|preparation|steps)\b[^.]{0,40}:?$", re.I)
_STOP_HEAD = re.compile(r"^(komentáře|diskuse|diskuze|hodnocení|podobné recepty|související|tip|tipy|comments|reviews|related|nutrition)\b", re.I)
_BULLET = re.compile(r"^[\-\*•·–—□▪◦]\s*")
_STEP_NUMBER = re.compile(r"^(?:krok\s*)?\d+\s*[.)]\s*", re.I)


def source_from_text(text: str) -> SourceRecipe:
    """Find 'Suroviny' / 'Postup' style headings in pasted text or a plain page."""
    lines = [line.strip() for line in text.splitlines()]
    ing_at = next((i for i, l in enumerate(lines) if _ING_HEAD.match(l)), None)
    step_at = next((i for i, l in enumerate(lines) if _STEP_HEAD.match(l) and (ing_at is None or i > ing_at)), None)
    if ing_at is None or step_at is None:
        return SourceRecipe(text=text)
    title = next((l for l in lines[:ing_at] if l and not _is_heading(l)), "")
    ingredients = [_BULLET.sub("", l) for l in lines[ing_at + 1:step_at] if l and not _is_heading(l)]
    steps = []
    for line in lines[step_at + 1:]:
        if _STOP_HEAD.match(line):
            break
        if line:
            steps.append(_STEP_NUMBER.sub("", _BULLET.sub("", line)))
    return SourceRecipe(title=title[:100], ingredient_lines=ingredients, steps=steps, text=text)


def page_to_source(html: str) -> SourceRecipe:
    parser = _PageParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # malformed HTML: use what was parsed
        pass
    structured = source_from_json_ld(parser.json_ld)
    if structured:
        return structured
    text = "".join(parser.text)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    return source_from_text("\n".join(line for line in lines if line)[:MAX_CHARS])


def page_to_text(html: str) -> str:
    return page_to_source(html).prompt_text()


# --- Exact amounts ---------------------------------------------------------------------------------

_NUMBER = r"\d+(?:[.,]\d+)?"
_EXACT = re.compile(r"(?<![\w.,])(" + _NUMBER + r")\s*(kg|dkg|dag|g|gr|l|dl|cl|ml|ks|kus|kusy|kusů)(?![\wá-ž])", re.I)
_ANY_NUMBER = re.compile(r"\d+(?:[.,]\d+)?|[½¼¾⅓⅔]")
_RANGE = re.compile(r"\d\s*[-–]\s*\d")
_FACTORS = {"kg": (1000, "g"), "dkg": (10, "g"), "dag": (10, "g"), "g": (1, "g"), "gr": (1, "g"),
            "l": (1000, "ml"), "dl": (100, "ml"), "cl": (10, "ml"), "ml": (1, "ml"),
            "ks": (1, "ks"), "kus": (1, "ks"), "kusy": (1, "ks"), "kusů": (1, "ks")}
_MEASURE_WORDS = re.compile(
    r"lžíc|lžič|hrn|šál|špet|bal|plech|konzerv|sklen|stroužk|svaz|hrst|kostk|plát|chuti|"
    r"cup|tbsp|tsp|tablespoon|teaspoon|can|pack|clove|bunch|pinch|slice|taste|oz|lb", re.I)


def _to_float(value: str) -> float:
    return float(value.replace(",", "."))


def exact_amount(line: str) -> Optional[tuple[float, str]]:
    """The amount when the line states it exactly in a metric unit ('1,5 kg' -> (1500, 'g')).
    None for ranges, several numbers ('2 plechovky (400 g)') or non-metric units."""
    if _RANGE.search(line):
        return None
    if len(_ANY_NUMBER.findall(line)) != 1:
        return None
    match = _EXACT.search(line)
    if not match:
        return None
    factor, unit = _FACTORS[match.group(2).lower()]
    return round(_to_float(match.group(1)) * factor, 3), unit


def exact_count(line: str) -> Optional[int]:
    """'3 vejce' -> 3: a plain count of pieces (no measure word, one number)."""
    if _RANGE.search(line) or len(_ANY_NUMBER.findall(line)) != 1 or _MEASURE_WORDS.search(line):
        return None
    if _EXACT.search(line):  # "500 g masa" is a weight, not 500 pieces
        return None
    match = re.match(r"^\s*(\d+)\s+\D", line)
    return int(match.group(1)) if match else None


def _needs_note(line: str) -> bool:
    """Show the source wording only when it carried an amount we had to convert."""
    return bool(_ANY_NUMBER.search(line) or _MEASURE_WORDS.search(line))


# --- Checking the AI draft against the source ---------------------------------------------------------

def _key(text: str) -> str:
    from ..normalize import fold

    return fold(text).strip(" .,;:-–")


def match_line(source_text: str, lines: list[str]) -> Optional[str]:
    """The source line an ingredient was parsed from (exact, else containment)."""
    key = _key(source_text)
    if not key:
        return None
    for line in lines:
        if _key(line) == key:
            return line
    for line in lines:
        other = _key(line)
        if other and (key in other or other in key) and min(len(key), len(other)) >= 0.6 * max(len(key), len(other)):
            return line
    return None


def missing_lines(draft: Any, source: SourceRecipe) -> list[str]:
    used = {match_line(i.source_text, source.ingredient_lines) for i in draft.ingredients}
    return [l for l in source.ingredient_lines if l not in used and not _is_heading(l)]


def _plain_steps(text: str) -> list[str]:
    steps = []
    for line in text.splitlines():
        line = _STEP_NUMBER.sub("", line.strip())
        if line and not _is_heading(line):
            steps.append(line)
    return steps


def _numbers(text: str) -> list[str]:
    return [n.replace(",", ".") for n in _ANY_NUMBER.findall(text)]


def step_problems(instructions: str, source_steps: list[str]) -> list[str]:
    """For translations: same number of steps, and every number of a step kept."""
    from collections import Counter

    wanted = [s for s in source_steps if not _is_heading(s)]
    got = _plain_steps(instructions)
    if len(got) != len(wanted):
        return [f"- instructions: the source has {len(wanted)} steps but you returned {len(got)}; "
                "translate every step separately, one per line, without merging or splitting"]
    problems = []
    for n, (src, out) in enumerate(zip(wanted, got), 1):
        lost = Counter(_numbers(src)) - Counter(_numbers(out))
        if lost:
            problems.append(f"- instructions step {n}: keep the numbers {', '.join(sorted(lost))} from the source")
    return problems[:10]


_KEY_FACTS = re.compile(r"\d+(?:[.,]\d+)?\s*(?:°|stup|min|hod|h\b|sec|s\b)", re.I)


def make_check(source: SourceRecipe) -> Callable[[Any], None]:
    """Problems sent back to the AI (one retry). See `finalize` for what happens if they remain."""
    from ..llm.base import DraftRejected

    def check(draft: Any) -> None:
        problems = []
        missing = missing_lines(draft, source)
        if missing:
            problems.append("- ingredients: these source lines have no entry (copy each line exactly into "
                            "source_text): " + " | ".join(missing[:10]))
        czech = (draft.source_language or "").lower().startswith("cs")
        if source.steps and not czech:
            problems += step_problems(draft.instructions, source.steps)
        if not source.structured:
            facts = {f.lower() for f in _KEY_FACTS.findall(source.text)}
            lost = sorted(f for f in facts if f.split()[0] not in " ".join(_numbers(draft.instructions)))
            if lost:
                problems.append("- instructions: keep every time and temperature from the source: " + ", ".join(lost[:10]))
        if problems:
            raise DraftRejected("\n".join(problems))

    return check


def finalize(draft: Any, source: SourceRecipe, url: str = "") -> "RecipeIn":
    """The recipe to store: the AI's parsing, with everything the source states exactly winning."""
    from ..schemas import Ingredient, RecipeIn

    czech = (draft.source_language or "").lower().startswith("cs")
    notes = [f"Zdroj: {url}"] if url else []

    ingredients = []
    for item in draft.ingredients:
        line = match_line(item.source_text, source.ingredient_lines) or item.source_text.strip()
        quantity, unit, note = item.quantity, item.unit, line
        exact = exact_amount(line)
        count = exact_count(line)
        if exact:
            quantity, unit, note = exact[0], exact[1], ""
        elif count and item.unit == "ks":
            quantity, note = count, ""
        if note and not _needs_note(note):
            note = ""
        ingredients.append(Ingredient(name=item.name, quantity=quantity, unit=unit,
                                      category=item.category, source_text=note[:150]))

    instructions = draft.instructions
    if source.steps:
        if czech:
            instructions = number_steps(source.steps)
        elif step_problems(draft.instructions, source.steps):
            instructions = number_steps(source.steps)
            notes.append("Postup je ponechaný v původním jazyce (překlad nezachoval všechny kroky).")

    missing = missing_lines(draft, source) if source.ingredient_lines else []
    if missing:
        notes.append("Nezpracované suroviny ze zdroje: " + "; ".join(missing))

    data = draft.model_dump(exclude={"ingredients", "source_language"})
    data.update(
        ingredients=ingredients,
        instructions=instructions[:20000],
        notes="\n".join(notes)[:4000],
    )
    if czech and source.title:
        data["title"] = source.title[:100]
    if source.servings:
        data["servings"] = source.servings
    if source.prep_mins is not None:
        data["prep_time_mins"] = min(source.prep_mins, 600)
    if source.cook_mins is not None:
        data["cook_time_mins"] = min(source.cook_mins, 1440)
    return RecipeIn.model_validate(data)
