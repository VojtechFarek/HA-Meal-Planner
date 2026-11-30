"""Home Assistant sensors and sync (SPEC §9), against FakeHAClient and a mocked Supervisor."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.clock import Clock, seconds_until
from app.config import Config
from app.db import init_db
from app.ha.client import HAError, SupervisorHAClient
from app.ha.fake import FakeHAClient
from app.ha.sync import (
    MAX_ATTR_BYTES,
    NO_PREP,
    NOTHING_PLANNED,
    HASync,
    build_states,
    person_slugs,
)
from app.main import create_app
from app.repositories import recipes as recipes_repo
from app.repositories import slots as slots_repo
from app.schemas import Person, RecipeIn
from app.services import batch

TODAY = date(2026, 6, 2)  # Tuesday
TOMORROW = TODAY + timedelta(days=1)
INGRESS = "/hassio/ingress/local_meal_planner"
ENTITIES = {
    "sensor.meal_planner_today_breakfast", "sensor.meal_planner_today_snack_am",
    "sensor.meal_planner_today_lunch", "sensor.meal_planner_today_snack_pm",
    "sensor.meal_planner_today_dinner", "sensor.meal_planner_tomorrow_prep",
    "sensor.meal_planner_protein_osoba_1", "sensor.meal_planner_protein_osoba_2",
}


@pytest.fixture
def database(tmp_path):
    return init_db(tmp_path / "test.db")


def _recipe(conn, fragment):
    return next(r for r in recipes_repo.list_recipes(conn) if fragment in r.title)


def _size(attributes):
    return len(json.dumps(attributes, ensure_ascii=False).encode("utf-8"))


# --- State payloads ---------------------------------------------------------------------------

def test_empty_day(database):
    with database.connection() as conn:
        states = build_states(conn, TODAY, INGRESS)
    assert set(states) == ENTITIES
    state, attrs = states["sensor.meal_planner_today_lunch"]
    assert state == NOTHING_PLANNED and attrs["ingress_url"] == INGRESS and attrs["ingredients"] == []
    assert states["sensor.meal_planner_tomorrow_prep"][0] == NO_PREP
    assert states["sensor.meal_planner_protein_osoba_1"][0] == "0"


def test_planned_day_payloads(database):
    with database.connection() as conn:
        chilli = _recipe(conn, "chilli")
        oats = _recipe(conn, "Overnight")
        source = slots_repo.upsert(conn, TODAY - timedelta(days=1), "dinner", chilli.id)
        batch.link_leftover(conn, source, TODAY, "lunch", 3)
        slots_repo.upsert(conn, TODAY, "breakfast", oats.id)
        # Tomorrow: oats (soak overnight) + chilli cooked fresh (soak beans) + a leftover (no prep)
        slots_repo.upsert(conn, TOMORROW, "breakfast", oats.id)
        slots_repo.upsert(conn, TOMORROW, "dinner", chilli.id)
        batch.link_leftover(conn, source, TOMORROW, "lunch", 3)
        states = build_states(conn, TODAY, INGRESS)

    lunch_state, lunch = states["sensor.meal_planner_today_lunch"]
    assert lunch_state == "Hovězí chilli con carne"
    assert lunch["is_leftover"] is True
    assert lunch["protein_by_person"] == {"Osoba 1": pytest.approx(76.8), "Osoba 2": pytest.approx(51.2)}
    assert lunch["prep_mins"] == 15 and lunch["cook_mins"] == 75
    # Ingredients for the household: 4-serving recipe x (2.0 / 4)
    assert "Hovězí mleté maso 400 g" in lunch["ingredients"]
    assert "instructions" not in lunch

    prep_state, prep = states["sensor.meal_planner_tomorrow_prep"]
    assert prep_state == ("Zalít ovesné vločky mlékem a dát přes noc do lednice / "
                          "Namočit červené fazole do studené vody")
    assert [i["slot"] for i in prep["items"]] == ["snídaně", "večeře"]
    assert prep["items"][1]["recipe"] == "Hovězí chilli con carne"

    protein_state, protein = states["sensor.meal_planner_protein_osoba_1"]
    # breakfast 34 + lunch 64 per serving = 98 x 1.2
    assert protein_state == str(round(98 * 1.2))
    assert protein["unit_of_measurement"] == "g" and protein["target_g"] == 160
    assert protein["percent"] == round(98 * 1.2 / 160 * 100)


def test_state_length_and_attribute_size(database):
    long_action = "Namočit " + "x" * 110
    with database.connection() as conn:
        big = RecipeIn.model_validate({
            "title": "V" * 100, "meal_type": "main", "servings": 2, "prep_time_mins": 1, "cook_time_mins": 1,
            "protein_per_serving_g": 50, "calories_per_serving": 500, "main_protein": "jine", "tags": [],
            "batch_friendly": False, "instructions": "Krok\n" * 1000,
            "advance_prep": [{"action": long_action, "hours_before": 12} for _ in range(10)],
            "ingredients": [{"name": f"Surovina s dlouhým názvem číslo {i:02d} " + "y" * 40,
                             "quantity": 100, "unit": "g", "category": "ostatni"} for i in range(40)],
        })
        rid = recipes_repo.create(conn, big, status="saved", source="manual")
        for slot_type in ("breakfast", "lunch", "dinner"):
            slots_repo.upsert(conn, TODAY, slot_type, rid)
            slots_repo.upsert(conn, TOMORROW, slot_type, rid)
        states = build_states(conn, TODAY, INGRESS)
    for entity_id, (state, attrs) in states.items():
        assert len(state) <= 255, entity_id
        assert _size(attrs) < MAX_ATTR_BYTES, entity_id
    lunch = states["sensor.meal_planner_today_lunch"][1]
    assert 0 < len(lunch["ingredients"]) <= 20
    assert states["sensor.meal_planner_tomorrow_prep"][0].endswith("…")


def test_person_slugs():
    persons = [Person(id=1, name="Vojta Ř.", daily_protein_target_g=1, portion_factor=1),
               Person(id=2, name="vojta r", daily_protein_target_g=1, portion_factor=1),
               Person(id=3, name="!!!", daily_protein_target_g=1, portion_factor=1)]
    assert person_slugs(persons) == {1: "vojta_r", 2: "vojta_r_2", 3: "osoba_3"}


# --- Sync loop ------------------------------------------------------------------------------------

def test_sync_pushes_all_and_reads_ha_info_once(database):
    fake = FakeHAClient(time_zone="Not/AZone")
    sync = HASync(database, fake, Clock())

    async def main():
        assert await sync.sync_now()
        assert await sync.sync_now()

    asyncio.run(main())
    assert set(fake.states) == ENTITIES
    assert [c for c in fake.calls if c[0] != "set_state"] == [("get_config", None), ("get_addon_info", None)]
    assert sync.ingress_url == INGRESS
    assert fake.states["sensor.meal_planner_today_lunch"]["attributes"]["ingress_url"] == INGRESS


def test_sync_errors_are_logged_not_raised(database, caplog):
    fake = FakeHAClient()
    fake.fail = True
    sync = HASync(database, fake, Clock())
    caplog.set_level(logging.WARNING)
    assert asyncio.run(sync.sync_now()) is False
    assert "Home Assistant sync failed" in caplog.text and sync.last_error
    fake.fail = False
    assert asyncio.run(sync.sync_now()) is True  # retried on the next tick
    assert sync.last_error is None and set(fake.states) == ENTITIES


def test_debounce_merges_quick_changes(database):
    fake = FakeHAClient()
    sync = HASync(database, fake, Clock(), debounce_s=0.05)

    async def main():
        for _ in range(5):
            sync.request_sync()
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)

    asyncio.run(main())
    assert sum(1 for c in fake.calls if c == ("set_state", "sensor.meal_planner_today_lunch")) == 1


def test_today_follows_ha_time_zone(database):
    with database.connection() as conn:
        slots_repo.upsert(conn, TOMORROW, "lunch", _recipe(conn, "chilli").id)
    fake = FakeHAClient()
    late_evening_utc = datetime(2026, 6, 2, 23, 30, tzinfo=timezone.utc)

    class FixedClock(Clock):
        def now(self):
            return late_evening_utc.astimezone(self.tz) if self.tz else late_evening_utc

    clock = FixedClock(tz=timezone(timedelta(hours=2)))  # 01:30 on June 3rd locally
    sync = HASync(database, fake, clock)
    sync._tz_loaded = True  # keep the injected zone
    asyncio.run(sync.sync_now())
    assert fake.states["sensor.meal_planner_today_lunch"]["state"] == "Hovězí chilli con carne"
    assert fake.states["sensor.meal_planner_today_lunch"]["attributes"]["date"] == "2026-06-03"


def test_seconds_until_0001():
    tz = timezone(timedelta(hours=1))
    assert seconds_until(datetime(2026, 6, 2, 23, 59, tzinfo=tz), 0, 1) == 120
    assert seconds_until(datetime(2026, 6, 3, 0, 1, tzinfo=tz), 0, 1) == 24 * 3600
    assert seconds_until(datetime(2026, 6, 3, 0, 0, 30, tzinfo=tz), 0, 1) == 30


# --- Supervisor client ------------------------------------------------------------------------------

TOKEN = "supervisor-SECRET-token"


def test_supervisor_client_requests():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/addons/self/info":
            return httpx.Response(200, json={"result": "ok", "data": {"slug": "abc_meal_planner"}})
        if request.url.path == "/core/api/config":
            return httpx.Response(200, json={"time_zone": "Europe/Prague"})
        return httpx.Response(200, json={"entity_id": "x"})

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = SupervisorHAClient(TOKEN, http)
            await client.set_state("sensor.meal_planner_today_lunch", "Guláš", {"a": 1})
            assert (await client.get_config())["time_zone"] == "Europe/Prague"
            assert (await client.get_addon_info())["slug"] == "abc_meal_planner"

    asyncio.run(main())
    post = seen[0]
    assert str(post.url) == "http://supervisor/core/api/states/sensor.meal_planner_today_lunch"
    assert post.headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(post.content) == {"state": "Guláš", "attributes": {"a": 1}}
    assert str(seen[2].url) == "http://supervisor/addons/self/info"


def test_supervisor_client_errors_hide_token():
    def handler(request):
        return httpx.Response(401, json={"message": "bad token " + TOKEN})

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await SupervisorHAClient(TOKEN, http).set_state("sensor.x", "1", {})

    with pytest.raises(HAError) as exc:
        asyncio.run(main())
    assert "401" in str(exc.value) and TOKEN not in str(exc.value)
    assert TOKEN not in repr(SupervisorHAClient(TOKEN, httpx.AsyncClient()))


# --- App wiring ---------------------------------------------------------------------------------------

def test_changes_request_a_sync(tmp_path):
    fake = FakeHAClient()
    app = create_app(Config(dev_mode=True, data_dir=tmp_path), ha_client=fake)
    with TestClient(app, headers={"HX-Request": "true"}) as client:
        calls = []
        app.state.ha_sync.request_sync = lambda: calls.append(1)
        client.get("/")
        assert calls == []  # reads don't trigger
        client.post("/planner/clear-week", data={"week": "2026-06-01"})
        assert calls == [1]
        client.post("/planner/slot/2026-06-01/lunch/set", data={"recipe_id": 99999})  # 404
        assert calls == [1]


def test_startup_sync_and_dev_endpoint(tmp_path):
    import time

    fake = FakeHAClient()
    with TestClient(create_app(Config(dev_mode=True, data_dir=tmp_path), ha_client=fake)) as client:
        for _ in range(50):  # the startup sync runs in the background
            if len(fake.states) == len(ENTITIES):
                break
            time.sleep(0.02)
        assert set(fake.states) == ENTITIES
        body = client.get("/dev/ha-states").json()
        assert set(body["states"]) == ENTITIES and body["last_error"] is None


def test_dev_endpoint_absent_in_prod(tmp_path):
    from app.config import INGRESS_PROXY_IP

    with TestClient(create_app(Config(dev_mode=False, data_dir=tmp_path), ha_client=FakeHAClient()),
                    client=(INGRESS_PROXY_IP, 1)) as client:
        assert client.get("/dev/ha-states").status_code == 404
