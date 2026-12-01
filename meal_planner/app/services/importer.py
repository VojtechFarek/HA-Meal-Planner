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
from html.parser import HTMLParser
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 2 * 1024 * 1024
MAX_CHARS = 12_000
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


def recipe_from_json_ld(blocks: list[str]) -> Optional[str]:
    for block in blocks:
        try:
            data = json.loads(block)
        except ValueError:
            continue
        recipe = _find_recipe(data)
        if not recipe:
            continue
        lines = [_clean(recipe.get("name", "Recept"))]
        if recipe.get("recipeYield"):
            yield_ = recipe["recipeYield"]
            lines.append("Porce: " + _clean(yield_[0] if isinstance(yield_, list) else yield_))
        for key, label in (("prepTime", "Příprava"), ("cookTime", "Vaření"), ("totalTime", "Celkem")):
            if recipe.get(key):
                lines.append(f"{label}: {_clean(recipe[key])}")
        ingredients = recipe.get("recipeIngredient") or recipe.get("ingredients") or []
        if isinstance(ingredients, str):
            ingredients = [ingredients]
        lines.append("Suroviny:")
        lines.extend(f"- {_clean(i)}" for i in ingredients)
        steps = _steps(recipe.get("recipeInstructions"))
        if steps:
            lines.append("Postup:")
            lines.extend(f"{n}. {_clean(s)}" for n, s in enumerate(steps, 1))
        if recipe.get("description"):
            lines.append("Popis: " + _clean(recipe["description"]))
        return "\n".join(lines)
    return None


def page_to_text(html: str) -> str:
    parser = _PageParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # malformed HTML: use what was parsed
        pass
    structured = recipe_from_json_ld(parser.json_ld)
    if structured:
        return structured[:MAX_CHARS]
    text = "".join(parser.text)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    text = "\n".join(line for line in lines if line)
    return text[:MAX_CHARS]
