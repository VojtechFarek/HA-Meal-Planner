"""Meal slots: one row per (date, slot_type) that has something planned."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from typing import Optional

_COLUMNS = "id, date, slot_type, recipe_id, batch_source_slot_id"


@dataclass(frozen=True)
class Slot:
    id: int
    date: date
    slot_type: str
    recipe_id: Optional[int]
    batch_source_slot_id: Optional[int]

    @property
    def is_leftover(self) -> bool:
        return self.batch_source_slot_id is not None


def _slot(row: sqlite3.Row) -> Slot:
    return Slot(
        id=row["id"],
        date=date.fromisoformat(row["date"]),
        slot_type=row["slot_type"],
        recipe_id=row["recipe_id"],
        batch_source_slot_id=row["batch_source_slot_id"],
    )


def list_range(conn: sqlite3.Connection, start: date, end: date) -> list[Slot]:
    """Slots with start <= date <= end."""
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM meal_slots WHERE date BETWEEN ? AND ? ORDER BY date",
        (start.isoformat(), end.isoformat()),
    )
    return [_slot(row) for row in rows]


def get(conn: sqlite3.Connection, day: date, slot_type: str) -> Optional[Slot]:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM meal_slots WHERE date = ? AND slot_type = ?",
        (day.isoformat(), slot_type),
    ).fetchone()
    return _slot(row) if row else None


def get_by_id(conn: sqlite3.Connection, slot_id: int) -> Optional[Slot]:
    row = conn.execute(f"SELECT {_COLUMNS} FROM meal_slots WHERE id = ?", (slot_id,)).fetchone()
    return _slot(row) if row else None


def leftovers_of(conn: sqlite3.Connection, source_slot_id: int) -> list[Slot]:
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM meal_slots WHERE batch_source_slot_id = ? ORDER BY date",
        (source_slot_id,),
    )
    return [_slot(row) for row in rows]


def leftover_counts(conn: sqlite3.Connection, source_ids: list[int]) -> dict[int, int]:
    """source slot id -> number of leftover slots linked to it (in any week)."""
    if not source_ids:
        return {}
    marks = ", ".join("?" for _ in source_ids)
    rows = conn.execute(
        f"SELECT batch_source_slot_id, COUNT(*) FROM meal_slots "
        f"WHERE batch_source_slot_id IN ({marks}) GROUP BY batch_source_slot_id",
        list(source_ids),
    )
    return {r[0]: r[1] for r in rows}


def using_recipe(conn: sqlite3.Connection, recipe_id: int) -> list[Slot]:
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM meal_slots WHERE recipe_id = ? ORDER BY date", (recipe_id,)
    )
    return [_slot(row) for row in rows]


def upsert(
    conn: sqlite3.Connection,
    day: date,
    slot_type: str,
    recipe_id: int,
    batch_source_slot_id: Optional[int] = None,
) -> int:
    conn.execute(
        "INSERT INTO meal_slots (date, slot_type, recipe_id, batch_source_slot_id) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (date, slot_type) DO UPDATE SET "
        "recipe_id = excluded.recipe_id, batch_source_slot_id = excluded.batch_source_slot_id",
        (day.isoformat(), slot_type, recipe_id, batch_source_slot_id),
    )
    return conn.execute(
        "SELECT id FROM meal_slots WHERE date = ? AND slot_type = ?", (day.isoformat(), slot_type)
    ).fetchone()[0]


def delete(conn: sqlite3.Connection, slot_id: int) -> None:
    conn.execute("DELETE FROM meal_slots WHERE id = ?", (slot_id,))
