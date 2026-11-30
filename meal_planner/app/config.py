"""Add-on configuration.

Production reads the Supervisor-written ``/data/options.json``. Dev mode
(``MEALPLANNER_DEV=1``) reads ``<repo>/dev-data/options.json`` and lets
``MEALPLANNER_*`` environment variables override single options.

Only infrastructure and secrets live here; household settings are in the DB.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

logger = logging.getLogger(__name__)

# Provider default models. Model names change, so this is the only place they live.
DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "mistral": "mistral-small-latest",
}
PROVIDER_LABELS: dict[str, str] = {"openai": "OpenAI", "mistral": "Mistral"}

LOG_LEVELS = ("debug", "info", "warning", "error")

PROD_DATA_DIR = Path("/data")
DEV_DATA_DIR = Path(__file__).resolve().parents[2] / "dev-data"

# The HA Supervisor ingress proxy; the only peer allowed outside dev mode.
INGRESS_PROXY_IP = "172.30.32.2"

# A valid ingress prefix, e.g. /api/hassio_ingress/AbC-123_xyz. Anything else
# is refused, so the prefix is always safe to put into URLs.
# "." and ".." segments are refused.
INGRESS_PATH_RE = re.compile(r"^(/(?!\.{1,2}(?:/|$))[A-Za-z0-9._~-]+)+$")


@dataclass(frozen=True)
class Config:
    dev_mode: bool = False
    data_dir: Path = PROD_DATA_DIR
    llm_provider: str = "openai"
    # repr=False keeps the key out of logs, tracebacks and debug output.
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = ""
    log_level: str = "info"
    # Dev only: pretend to sit behind HA ingress at this prefix.
    dev_ingress: str = ""
    # Dev only: use the offline MockLLMClient when no API key is set.
    use_mock_llm: bool = False

    @property
    def ai_enabled(self) -> bool:
        return bool(self.llm_api_key)

    @property
    def effective_model(self) -> str:
        return self.llm_model or DEFAULT_MODELS[self.llm_provider]

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mealplanner.db"


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _read_options(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.error("Cannot read %s: %s", path, type(exc).__name__)
        return {}
    return data if isinstance(data, dict) else {}


def load_config(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    dev_mode = _truthy(env.get("MEALPLANNER_DEV"))

    if dev_mode:
        data_dir = Path(env.get("MEALPLANNER_DATA_DIR") or DEV_DATA_DIR)
    else:
        data_dir = PROD_DATA_DIR

    options = _read_options(data_dir / "options.json")
    if dev_mode:
        for key in ("llm_provider", "llm_api_key", "llm_model", "log_level"):
            env_value = env.get(f"MEALPLANNER_{key.upper()}")
            if env_value is not None:
                options[key] = env_value

    provider = str(options.get("llm_provider") or "openai").strip().lower()
    if provider not in DEFAULT_MODELS:
        logger.warning("Unknown llm_provider %r, using openai", provider)
        provider = "openai"

    log_level = str(options.get("log_level") or "info").strip().lower()
    if log_level not in LOG_LEVELS:
        log_level = "info"

    dev_ingress = ""
    if dev_mode:
        dev_ingress = (env.get("MEALPLANNER_DEV_INGRESS") or "").strip().rstrip("/")
        if dev_ingress and not INGRESS_PATH_RE.match(dev_ingress):
            # e.g. Git Bash on Windows rewrites "/fake-ingress" to "C:/Program Files/Git/..."
            logger.warning("Ignoring invalid MEALPLANNER_DEV_INGRESS %r", dev_ingress)
            dev_ingress = ""

    api_key = str(options.get("llm_api_key") or "").strip()
    # MEALPLANNER_NO_AI=1 lets dev mode exercise the no-AI UI instead of the mock.
    use_mock_llm = dev_mode and not api_key and not _truthy(env.get("MEALPLANNER_NO_AI"))

    return Config(
        dev_mode=dev_mode,
        data_dir=data_dir,
        llm_provider=provider,
        llm_api_key=api_key,
        use_mock_llm=use_mock_llm,
        llm_model=str(options.get("llm_model") or "").strip(),
        log_level=log_level,
        dev_ingress=dev_ingress,
    )
