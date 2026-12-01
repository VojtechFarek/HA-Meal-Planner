"""Home Assistant access through the Supervisor proxy (plain httpx, no SDK)."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any

import httpx

logger = logging.getLogger(__name__)

CORE_API = "http://supervisor/core/api"
ADDON_INFO_URL = "http://supervisor/addons/self/info"
TIMEOUT_S = 10.0


class HAError(Exception):
    """A Home Assistant call failed (message is safe to log)."""


class HAClient(ABC):
    @abstractmethod
    async def set_state(self, entity_id: str, state: str, attributes: dict[str, Any]) -> None: ...

    @abstractmethod
    async def get_config(self) -> dict[str, Any]: ...

    @abstractmethod
    async def call_service(self, domain: str, service: str, data: dict[str, Any]) -> None: ...

    @abstractmethod
    async def get_addon_info(self) -> dict[str, Any]: ...


class SupervisorHAClient(HAClient):
    def __init__(self, token: str, http: httpx.AsyncClient) -> None:
        if not token:
            raise ValueError("SUPERVISOR_TOKEN is required")
        self._token = token
        self._http = http

    def __repr__(self) -> str:  # never show the token
        return "SupervisorHAClient()"

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            resp = await self._http.request(method, url, headers=headers, timeout=TIMEOUT_S, **kwargs)
        except httpx.HTTPError as exc:
            raise HAError(f"{method} {url}: {type(exc).__name__}") from None
        if resp.status_code >= 400:
            raise HAError(f"{method} {url}: HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError:
            raise HAError(f"{method} {url}: invalid JSON") from None

    async def set_state(self, entity_id: str, state: str, attributes: dict[str, Any]) -> None:
        await self._request(
            "POST", f"{CORE_API}/states/{entity_id}", json={"state": state, "attributes": attributes}
        )

    async def get_config(self) -> dict[str, Any]:
        return await self._request("GET", f"{CORE_API}/config")

    async def call_service(self, domain: str, service: str, data: dict[str, Any]) -> None:
        await self._request("POST", f"{CORE_API}/services/{domain}/{service}", json=data)

    async def get_addon_info(self) -> dict[str, Any]:
        body = await self._request("GET", ADDON_INFO_URL)
        return body.get("data", {}) if isinstance(body, dict) else {}
