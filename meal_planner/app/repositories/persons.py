from __future__ import annotations

import sqlite3

from ..schemas import Person


def list_persons(conn: sqlite3.Connection) -> list[Person]:
    rows = conn.execute(
        "SELECT id, name, daily_protein_target_g, portion_factor FROM persons ORDER BY id"
    ).fetchall()
    return [Person(**dict(row)) for row in rows]


def update_person(conn: sqlite3.Connection, person: Person) -> None:
    cur = conn.execute(
        "UPDATE persons SET name = ?, daily_protein_target_g = ?, portion_factor = ? WHERE id = ?",
        (person.name, person.daily_protein_target_g, person.portion_factor, person.id),
    )
    if cur.rowcount != 1:
        raise LookupError(f"person {person.id} not found")
