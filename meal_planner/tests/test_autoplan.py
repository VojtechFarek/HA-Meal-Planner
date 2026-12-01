"""Weekly auto-plan: schedule, catch-up, no double runs, notification (SPEC follow-up)."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.clock import Clock
from app.config import Config
from app.db import init_db
from app.ha.client import SupervisorHAClient
from app.ha.fake import FakeHAClient
from app.llm.mock import MockLLMClient
from app.main import create_app
from app.repositories import settings as settings_repo
from app.repositories import slots as slots_repo
from app.schemas import HouseholdSettings
from app.services.autoplan import (
    LAST_RUN_KEY,
    AutoPlanner,
    PlanOutcome,
    last_due,
    notification_text,
    plan_week,
)

TZ = timezone(timedelta(hours=1))
SUNDAY_18 = datetime(2026, 6, 7, 18, 0, tzinfo=TZ)  # Sunday; next week starts Mon 8 June


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def database(tmp_path):
    db = init_db(tmp_path / "t.db")
    with db.connection() as conn:
        settings_repo.save(conn, HouseholdSettings(
            auto_plan_enabled=True, auto_plan_weekday=6, auto_plan_hour=18,
            notify_service="notify.mobile_app_telefon",
        ))
    return db


def _planner(database, fake=None, llm=None):
    return AutoPlanner(database, llm_getter=lambda: llm, ha_client=fake, clock=Clock(TZ),
                       url_getter=lambda: "/hassio/ingress/x")


def _set_last(database, when):
    with database.connection() as conn:
        settings_repo.set_internal(conn, LAST_RUN_KEY, when.isoformat())


def _next_week_slots(database):
    with database.connection() as conn:
        return slots_repo.list_range(conn, date(2026, 6, 8), date(2026, 6, 14))


# --- Schedule maths ------------------------------------------------------------------------------

@pytest.mark.parametrize("now, expected", [
    (datetime(2026, 6, 7, 18, 0, tzinfo=TZ), datetime(2026, 6, 7, 18, 0, tzinfo=TZ)),   # exactly due
    (datetime(2026, 6, 7, 17, 59, tzinfo=TZ), datetime(2026, 5, 31, 18, 0, tzinfo=TZ)),  # just before
    (datetime(2026, 6, 10, 9, 0, tzinfo=TZ), datetime(2026, 6, 7, 18, 0, tzinfo=TZ)),   # Wednesday
])
def test_last_due(now, expected):
    assert last_due(now, weekday=6, hour=18) == expected


# --- tick() ---------------------------------------------------------------------------------------

def test_disabled_does_nothing(database):
    with database.connection() as conn:
        settings_repo.save(conn, HouseholdSettings(auto_plan_enabled=False))
    assert run(_planner(database).tick(SUNDAY_18)) is None
    assert _next_week_slots(database) == []


def test_first_enable_starts_counting_without_running(database):
    assert run(_planner(database).tick(SUNDAY_18 + timedelta(minutes=5))) is None
    assert _next_week_slots(database) == []
    with database.connection() as conn:
        assert settings_repo.get_internal(conn, LAST_RUN_KEY)


def test_runs_when_due_once_and_notifies(database):
    _set_last(database, SUNDAY_18 - timedelta(days=3))
    fake = FakeHAClient()
    auto = _planner(database, fake)
    outcome = run(auto.tick(SUNDAY_18 + timedelta(minutes=1)))
    assert isinstance(outcome, PlanOutcome) and outcome.week_start == date(2026, 6, 8)
    assert len(_next_week_slots(database)) >= 30  # next week filled from the cookbook (no AI)

    (domain, service, data) = fake.service_calls[0]
    assert (domain, service) == ("notify", "mobile_app_telefon")
    assert data["title"] == "Jídelníček" and data["message"].startswith("Příští týden je naplánovaný")
    assert data["data"] == {"url": "/hassio/ingress/x", "clickAction": "/hassio/ingress/x"}

    # Ten minutes later (or after a restart): not again.
    assert run(auto.tick(SUNDAY_18 + timedelta(minutes=11))) is None
    assert len(fake.service_calls) == 1


def test_catch_up_after_short_downtime_but_not_long(database):
    _set_last(database, SUNDAY_18 - timedelta(days=7))
    assert run(_planner(database).tick(SUNDAY_18 + timedelta(hours=3))) is not None  # back within 12 h

    _set_last(database, SUNDAY_18 - timedelta(days=7))
    with database.connection() as conn:
        conn.execute("DELETE FROM meal_slots")
    assert run(_planner(database).tick(SUNDAY_18 + timedelta(days=2))) is None  # Tuesday: too late
    assert _next_week_slots(database) == []


def test_uses_ai_for_the_rest(database):
    _set_last(database, SUNDAY_18 - timedelta(days=1))
    outcome = run(_planner(database, llm=MockLLMClient()).tick(SUNDAY_18))
    assert outcome.ai_filled >= 1
    assert len(_next_week_slots(database)) == 35


def test_notification_failure_does_not_break_planning(database):
    _set_last(database, SUNDAY_18 - timedelta(days=1))
    fake = FakeHAClient()
    fake.fail = True
    assert run(_planner(database, fake).tick(SUNDAY_18)) is not None
    assert _next_week_slots(database)


def test_plan_week_only_fills_empty_slots(database):
    with database.connection() as conn:
        rid = conn.execute("SELECT id FROM recipes WHERE title LIKE '%chilli%'").fetchone()[0]
        slots_repo.upsert(conn, date(2026, 6, 8), "lunch", rid)
    run(plan_week(database, None, date(2026, 6, 8)))
    with database.connection() as conn:
        assert slots_repo.get(conn, date(2026, 6, 8), "lunch").recipe_id == rid


def test_notification_text():
    text = notification_text(PlanOutcome(date(2026, 6, 8), placed=31, leftovers=8, ai_filled=2,
                                         unfilled=["a", "b"]))
    assert text == ("Příští týden je naplánovaný: 33 jídel (8× zbytky, 2 nové recepty od AI). "
                    "2 jídla zbývají doplnit ručně. Nákupní seznam je připravený.")
    one = notification_text(PlanOutcome(date(2026, 6, 8), placed=34, ai_filled=1, unfilled=["a"]))
    assert one == ("Příští týden je naplánovaný: 35 jídel (1 nový recept od AI). "
                   "1 jídlo zbývá doplnit ručně. Nákupní seznam je připravený.")


# --- HA client & settings page ---------------------------------------------------------------------

def test_supervisor_call_service():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=[])

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await SupervisorHAClient("tok", http).call_service("notify", "mobile_app_x", {"message": "Ahoj"})

    run(main())
    assert str(seen[0].url) == "http://supervisor/core/api/services/notify/mobile_app_x"
    assert json.loads(seen[0].content) == {"message": "Ahoj"}


HX = {"HX-Request": "true"}


@pytest.fixture
def client(tmp_path):
    fake = FakeHAClient()
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path), ha_client=fake), headers=HX) as c:
        c.fake = fake
        yield c


def test_settings_save_autoplan(client):
    assert "Automatické plánování" in client.get("/settings").text
    client.post("/settings/autoplan", data={"auto_plan_enabled": "on", "auto_plan_weekday": "5",
                                           "auto_plan_hour": "9", "notify_service": " notify.mobile_app_jana "})
    with client.app.state.db.connection() as conn:
        s = settings_repo.load(conn)
    assert (s.auto_plan_enabled, s.auto_plan_weekday, s.auto_plan_hour, s.notify_service) == \
        (True, 5, 9, "notify.mobile_app_jana")


def test_settings_rejects_bad_notify_service(client):
    html = client.post("/settings/autoplan", data={"auto_plan_weekday": "6", "auto_plan_hour": "18",
                                                  "notify_service": "light.turn_on"}).text
    assert "notify.mobile_app_telefon" in html
    with client.app.state.db.connection() as conn:
        assert settings_repo.load(conn).notify_service == ""


def test_test_notification(client):
    resp = client.post("/settings/notify-test", data={"notify_service": "notify.mobile_app_telefon"})
    assert "odesláno" in json.loads(resp.headers["HX-Trigger"])["toast"]["message"]
    assert client.fake.service_calls[-1][:2] == ("notify", "mobile_app_telefon")

    bad = client.post("/settings/notify-test", data={"notify_service": "rm -rf"})
    assert "error" in bad.headers["HX-Trigger"]

    client.fake.fail = True
    failed = client.post("/settings/notify-test", data={"notify_service": "notify.mobile_app_telefon"})
    assert "nepodařilo" in json.loads(failed.headers["HX-Trigger"])["toast"]["message"]
