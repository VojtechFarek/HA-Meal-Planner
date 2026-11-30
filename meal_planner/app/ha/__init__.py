"""Home Assistant integration: client (real / fake) and sensor sync."""

from __future__ import annotations

import logging
import os

import httpx

from ..config import Config
from .client import HAClient, SupervisorHAClient
from .fake import FakeHAClient

logger = logging.getLogger(__name__)


def create_ha_client(config: Config, http: httpx.AsyncClient) -> HAClient:
    """Real Supervisor client in the add-on; the recording fake in dev mode."""
    if config.dev_mode:
        return FakeHAClient()
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        logger.warning("SUPERVISOR_TOKEN missing: Home Assistant sensors are disabled")
        return FakeHAClient()
    return SupervisorHAClient(token, http)
