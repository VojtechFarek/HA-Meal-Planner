"""Finding the Supervisor token, and disabling sync (not faking it) without one."""

from __future__ import annotations

import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import INGRESS_PROXY_IP, Config
from app.ha import create_ha_client, find_supervisor_token
from app.ha.client import SupervisorHAClient
from app.ha.fake import FakeHAClient
from app.main import create_app


def test_token_from_environment(tmp_path):
    assert find_supervisor_token({"SUPERVISOR_TOKEN": " abc "}, tmp_path) == "abc"
    assert find_supervisor_token({"HASSIO_TOKEN": "legacy"}, tmp_path) == "legacy"


def test_token_from_s6_container_environment(tmp_path):
    (tmp_path / "SUPERVISOR_TOKEN").write_text("from-s6\n", encoding="utf-8")
    assert find_supervisor_token({}, tmp_path) == "from-s6"
    assert find_supervisor_token({"SUPERVISOR_TOKEN": "env-wins"}, tmp_path) == "env-wins"


def test_no_token_anywhere(tmp_path):
    assert find_supervisor_token({}, tmp_path / "missing") == ""


def test_client_choice(tmp_path, monkeypatch, caplog):
    http = httpx.AsyncClient()
    assert isinstance(create_ha_client(Config(dev_mode=True), http), FakeHAClient)

    monkeypatch.setattr("app.ha.find_supervisor_token", lambda: "tok")
    assert isinstance(create_ha_client(Config(dev_mode=False), http), SupervisorHAClient)

    monkeypatch.setattr("app.ha.find_supervisor_token", lambda: "")
    caplog.set_level(logging.ERROR)
    assert create_ha_client(Config(dev_mode=False), http) is None  # no silent fake in production
    assert "sensors are disabled" in caplog.text


def test_app_runs_without_sync_when_no_token(tmp_path, monkeypatch):
    monkeypatch.setattr("app.ha.find_supervisor_token", lambda: "")
    app = create_app(Config(dev_mode=False, data_dir=tmp_path))
    with TestClient(app, client=(INGRESS_PROXY_IP, 1), headers={"HX-Request": "true"}) as c:
        assert app.state.ha_sync is None
        assert c.get("/").status_code == 200
        # Changes still work; the sync trigger simply has nothing to call.
        assert c.post("/planner/clear-week", data={"week": "2026-06-01"}).status_code == 200


def test_first_successful_sync_is_logged_at_info(tmp_path, caplog):
    import asyncio

    from app.clock import Clock
    from app.db import init_db
    from app.ha.sync import HASync

    sync = HASync(init_db(tmp_path / "t.db"), FakeHAClient(), Clock())
    caplog.set_level(logging.INFO, logger="app.ha.sync")
    asyncio.run(sync.sync_now())
    asyncio.run(sync.sync_now())
    infos = [r for r in caplog.records if r.levelno == logging.INFO and "Synced" in r.message]
    assert len(infos) == 1
