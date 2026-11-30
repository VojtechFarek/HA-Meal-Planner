"""Home Assistant integration: client (real / fake) and sensor sync."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Mapping, Optional

import httpx

from ..config import Config
from .client import HAClient, SupervisorHAClient
from .fake import FakeHAClient

logger = logging.getLogger(__name__)

# s6-overlay (the process manager in HA base images) keeps the container's
# environment here; a CMD started by it may not inherit SUPERVISOR_TOKEN directly.
S6_ENV_DIR = Path("/run/s6/container_environment")
TOKEN_NAMES = ("SUPERVISOR_TOKEN", "HASSIO_TOKEN")  # HASSIO_TOKEN: legacy name


def find_supervisor_token(env: Optional[Mapping[str, str]] = None, s6_dir: Path = S6_ENV_DIR) -> str:
    env = os.environ if env is None else env
    for name in TOKEN_NAMES:
        value = (env.get(name) or "").strip()
        if value:
            return value
    for name in TOKEN_NAMES:
        try:
            value = (s6_dir / name).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    return ""


def create_ha_client(config: Config, http: httpx.AsyncClient) -> Optional[HAClient]:
    """Real Supervisor client in the add-on; the recording fake in dev mode;
    None (sensors disabled) when the add-on has no token."""
    if config.dev_mode:
        logger.info("Home Assistant: fake client (dev mode)")
        return FakeHAClient()
    token = find_supervisor_token()
    if not token:
        logger.error(
            "SUPERVISOR_TOKEN not found (environment or %s): Home Assistant sensors are disabled",
            S6_ENV_DIR,
        )
        return None
    logger.info("Home Assistant: Supervisor API")
    return SupervisorHAClient(token, http)
