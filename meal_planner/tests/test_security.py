"""Security hardening found in the pre-publish audit."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import INGRESS_PATH_RE, INGRESS_PROXY_IP, Config
from app.ha.fake import FakeHAClient
from app.main import create_app

HX = {"HX-Request": "true"}
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100


@pytest.fixture
def client(tmp_path):
    app = create_app(Config(dev_mode=False, data_dir=tmp_path), ha_client=FakeHAClient())
    with TestClient(app, client=(INGRESS_PROXY_IP, 1)) as c:
        yield c


@pytest.mark.parametrize("path", ["/", "/cookbook", "/static/app.js", "/health"])
def test_security_headers(client, path):
    headers = client.get(path).headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "same-origin"
    csp = headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'self'" in csp and "object-src 'none'" in csp


def test_security_headers_on_rejections(tmp_path):
    app = create_app(Config(dev_mode=False, data_dir=tmp_path), ha_client=FakeHAClient())
    with TestClient(app, client=("10.0.0.5", 1)) as c:
        resp = c.get("/")
        assert resp.status_code == 403 and resp.headers["x-content-type-options"] == "nosniff"


def test_photo_served_with_nosniff(client):
    client.post("/cookbook/1/photo", files={"photo": ("a.jpg", JPEG, "image/jpeg")}, headers=HX)
    resp = client.get("/photos/1")
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_oversized_upload_rejected_before_parsing(client):
    big = JPEG + b"\x00" * (9 * 1024 * 1024)
    resp = client.post("/cookbook/1/photo", files={"photo": ("big.jpg", big, "image/jpeg")}, headers=HX)
    assert resp.status_code == 413
    assert client.get("/photos/1").status_code == 404


def test_upload_without_length_rejected(client):
    def chunks():
        yield b"--x\r\n"

    resp = client.post("/cookbook/1/photo", content=chunks(),
                       headers={**HX, "Content-Type": "multipart/form-data; boundary=x"})
    assert resp.status_code == 411


@pytest.mark.parametrize("prefix, ok", [
    ("/api/hassio_ingress/AbC-123_xyz", True),
    ("/fake-ingress", True),
    ("/a/../../b", False),
    ("/a/./b", False),
    ("/..", False),
    ("//evil.example", False),
    ("/a b", False),
    ("/a/..b", True),  # not a dot segment
])
def test_ingress_prefix_pattern(prefix, ok):
    assert bool(INGRESS_PATH_RE.match(prefix)) == ok
