"""In-memory Home Assistant for dev mode and tests: records every call."""

from __future__ import annotations

import copy
from typing import Any

from .client import HAClient, HAError


class FakeHAClient(HAClient):
    def __init__(self, time_zone: str = "Europe/Prague", slug: str = "local_meal_planner") -> None:
        self.states: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, Any]] = []
        self.service_calls: list[tuple[str, str, dict[str, Any]]] = []
        self.time_zone = time_zone
        self.slug = slug
        self.fail = False  # simulate HA being down

    def _check(self) -> None:
        if self.fail:
            raise HAError("fake HA is down")

    async def set_state(self, entity_id: str, state: str, attributes: dict[str, Any]) -> None:
        self.calls.append(("set_state", entity_id))
        self._check()
        self.states[entity_id] = {"state": state, "attributes": copy.deepcopy(attributes)}

    async def call_service(self, domain: str, service: str, data: dict[str, Any]) -> None:
        self.calls.append(("call_service", f"{domain}.{service}"))
        self._check()
        self.service_calls.append((domain, service, copy.deepcopy(data)))

    async def get_config(self) -> dict[str, Any]:
        self.calls.append(("get_config", None))
        self._check()
        return {"time_zone": self.time_zone}

    async def get_addon_info(self) -> dict[str, Any]:
        self.calls.append(("get_addon_info", None))
        self._check()
        return {"slug": self.slug, "ingress_url": f"/api/hassio_ingress/fake-{self.slug}/"}
