"""Household settings: one JSON value per key; missing or invalid keys use defaults."""

from __future__ import annotations

import json
import logging
import sqlite3

from pydantic import ValidationError

from ..schemas import HouseholdSettings

logger = logging.getLogger(__name__)


def load(conn: sqlite3.Connection) -> HouseholdSettings:
    defaults = HouseholdSettings().model_dump()
    stored: dict = {}
    for row in conn.execute("SELECT key, value_json FROM settings"):
        if row["key"] not in defaults:
            continue
        try:
            stored[row["key"]] = json.loads(row["value_json"])
        except ValueError:
            logger.warning("Ignoring unreadable setting %s", row["key"])
    try:
        return HouseholdSettings.model_validate({**defaults, **stored})
    except ValidationError:
        pass
    # Apply keys one by one so a single bad value doesn't reset everything.
    merged = dict(defaults)
    for key, value in stored.items():
        try:
            HouseholdSettings.model_validate({**merged, key: value})
        except ValidationError:
            logger.warning("Ignoring invalid setting %s", key)
            continue
        merged[key] = value
    return HouseholdSettings.model_validate(merged)


def save(conn: sqlite3.Connection, settings: HouseholdSettings) -> None:
    for key, value in settings.model_dump().items():
        conn.execute(
            "INSERT INTO settings (key, value_json) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value_json = excluded.value_json",
            (key, json.dumps(value, ensure_ascii=False)),
        )


# --- Internal state (keys starting with "_", never part of HouseholdSettings) ---------

def get_internal(conn: sqlite3.Connection, key: str):
    assert key.startswith("_")
    row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def set_internal(conn: sqlite3.Connection, key: str, value) -> None:
    assert key.startswith("_")
    conn.execute(
        "INSERT INTO settings (key, value_json) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value_json = excluded.value_json",
        (key, json.dumps(value, ensure_ascii=False)),
    )
