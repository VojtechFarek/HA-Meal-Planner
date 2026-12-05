"""Ingress prefix, source IP restriction and CSRF header check (SPEC §5)."""

from __future__ import annotations

from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app

from .conftest import INGRESS_PREFIX

PAGES = [
    "/",
    "/?week=2026-06-01",
    "/cookbook",
    "/cookbook/list",
    "/cookbook/add",
    "/cookbook/add?mode=ai",
    "/cookbook/add?mode=import",
    "/cookbook/new",
    "/cookbook/1",
    "/cookbook/1/edit",
    "/planner/slot/2026-06-01/lunch/swap",
    "/planner/slot/2026-06-01/lunch",
    "/planner/print?week=2026-06-01",
    "/planner/slot/2026-06-02/dinner/leftover",
    "/shopping",
    "/shopping?week=2026-06-01",
    "/shopping/list?week=2026-06-01",
    "/settings",
]
URL_ATTRS = {"href", "src", "action", "hx-get", "hx-post", "hx-put", "hx-patch", "hx-delete"}
GET_ATTRS = {"href", "src", "hx-get"}


class _UrlCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in URL_ATTRS and value is not None:
                self.urls.append((tag, name, value))


def collect_urls(html: str) -> list[tuple[str, str, str]]:
    parser = _UrlCollector()
    parser.feed(html)
    # In-page anchors (#section) never reach the server.
    return [u for u in parser.urls if not u[2].startswith("#")]


@pytest.mark.parametrize("page", PAGES)
def test_every_url_uses_ingress_prefix(ingress_client: TestClient, page: str):
    resp = ingress_client.get(page)
    assert resp.status_code == 200
    urls = collect_urls(resp.text)
    if not page.startswith("/planner/slot/"):  # modals may legitimately have no links
        assert urls, "page should contain links"
    for tag, attr, url in urls:
        assert url.startswith(INGRESS_PREFIX + "/"), f"<{tag} {attr}={url!r}> lacks ingress prefix"


@pytest.mark.parametrize("page", PAGES)
def test_every_link_resolves(ingress_client: TestClient, page: str):
    """The ingress proxy strips the prefix, so each URL minus the prefix must work."""
    for _tag, attr, url in collect_urls(ingress_client.get(page).text):
        if attr not in GET_ATTRS:
            continue
        path = url[len(INGRESS_PREFIX):]
        assert ingress_client.get(path).status_code == 200, url


def test_all_four_tabs_in_nav(client: TestClient):
    html = client.get("/").text
    for label in ("Plánovač", "Kuchařka", "Nákup", "Nastavení"):
        assert label in html


def test_no_prefix_without_ingress(client: TestClient):
    for _tag, _attr, url in collect_urls(client.get("/").text):
        assert url.startswith("/") and not url.startswith("//")


def test_invalid_ingress_header_rejected(client: TestClient):
    resp = client.get("/", headers={"X-Ingress-Path": '/x"><script>alert(1)</script>'})
    assert resp.status_code == 400


def test_dev_fake_ingress_prefix(tmp_path):
    config = Config(dev_mode=True, data_dir=tmp_path, dev_ingress="/fake-ingress")
    with TestClient(create_app(config)) as c:
        resp = c.get("/fake-ingress/cookbook")
        assert resp.status_code == 200
        urls = collect_urls(resp.text)
        assert urls
        assert all(u.startswith("/fake-ingress/") for _t, _a, u in urls)
        for _t, attr, url in urls:
            if attr in GET_ATTRS:
                assert c.get(url).status_code == 200, url
        # Unprefixed paths keep working too.
        assert c.get("/cookbook").status_code == 200


def test_health(client: TestClient):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


# --- Source IP restriction -------------------------------------------------

def test_prod_rejects_other_source_ip(prod_config):
    with TestClient(create_app(prod_config), client=("192.168.1.50", 5000)) as c:
        assert c.get("/").status_code == 403
        assert c.get("/health").status_code == 403
        assert c.get("/static/app.js").status_code == 403


def test_prod_rejects_spoofed_forwarded_for(prod_config):
    with TestClient(create_app(prod_config), client=("192.168.1.50", 5000)) as c:
        assert c.get("/", headers={"X-Forwarded-For": "172.30.32.2"}).status_code == 403


def test_prod_accepts_ingress_proxy(ingress_client: TestClient):
    assert ingress_client.get("/health").status_code == 200


def test_dev_mode_allows_any_ip(client: TestClient):
    assert client.get("/").status_code == 200


# --- CSRF ------------------------------------------------------------------

@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_mutation_without_hx_request_rejected(ingress_client: TestClient, method: str):
    assert ingress_client.request(method, "/settings").status_code == 403


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_mutation_without_hx_request_rejected_in_dev(client: TestClient, method: str):
    assert client.request(method, "/settings").status_code == 403


def test_mutation_with_hx_request_passes_csrf_check(ingress_client: TestClient):
    # No POST route exists yet, so passing the check means reaching the router (405).
    resp = ingress_client.post("/settings", headers={"HX-Request": "true"})
    assert resp.status_code == 405


def test_get_without_hx_request_allowed(ingress_client: TestClient):
    assert ingress_client.get("/settings").status_code == 200
