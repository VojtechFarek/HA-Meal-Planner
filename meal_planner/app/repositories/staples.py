"""Skip-staples (never put on the shopping list) and brand preferences."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ..normalize import normalize_name


def list_staples(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT ingredient_name FROM skip_staples ORDER BY ingredient_name")
    return [row[0] for row in rows]


def add_staple(conn: sqlite3.Connection, name: str) -> str:
    key = normalize_name(name)
    if not key:
        raise ValueError("empty name")
    conn.execute("INSERT OR IGNORE INTO skip_staples (ingredient_name) VALUES (?)", (key,))
    return key


def remove_staple(conn: sqlite3.Connection, name: str) -> None:
    conn.execute("DELETE FROM skip_staples WHERE ingredient_name = ?", (normalize_name(name),))


@dataclass(frozen=True)
class BrandPreference:
    id: int
    ingredient_name: str
    preferred_product: str
    note: str


def list_brands(conn: sqlite3.Connection) -> list[BrandPreference]:
    rows = conn.execute(
        "SELECT id, ingredient_name, preferred_product, note FROM brand_preferences "
        "ORDER BY ingredient_name"
    )
    return [BrandPreference(**dict(row)) for row in rows]


def brand_map(conn: sqlite3.Connection) -> dict[str, str]:
    """normalized ingredient name -> preferred product"""
    return {b.ingredient_name: b.preferred_product for b in list_brands(conn)}


def upsert_brand(conn: sqlite3.Connection, ingredient_name: str, preferred_product: str, note: str = "") -> int:
    key = normalize_name(ingredient_name)
    product = preferred_product.strip()
    if not key or not product:
        raise ValueError("ingredient name and product are required")
    conn.execute(
        "INSERT INTO brand_preferences (ingredient_name, preferred_product, note) VALUES (?, ?, ?) "
        "ON CONFLICT (ingredient_name) DO UPDATE SET "
        "preferred_product = excluded.preferred_product, note = excluded.note",
        (key, product, note.strip()),
    )
    return conn.execute(
        "SELECT id FROM brand_preferences WHERE ingredient_name = ?", (key,)
    ).fetchone()[0]


def delete_brand(conn: sqlite3.Connection, brand_id: int) -> None:
    conn.execute("DELETE FROM brand_preferences WHERE id = ?", (brand_id,))
