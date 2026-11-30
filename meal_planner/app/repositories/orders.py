"""Order history (orders + order_items) and the per-week fridge checklist."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable


@dataclass(frozen=True)
class OrderItem:
    name: str
    quantity: float
    unit: str
    category: str
    ordered_at: datetime


@dataclass(frozen=True)
class Order:
    id: int
    ordered_at: datetime
    week_start: date
    export_text: str
    item_count: int


def create_order(
    conn: sqlite3.Connection,
    ordered_at: datetime,
    week_start: date,
    export_text: str,
    items: Iterable[tuple[str, float, str, str]],
) -> int:
    cur = conn.execute(
        "INSERT INTO orders (ordered_at, week_start, export_text) VALUES (?, ?, ?)",
        (ordered_at.isoformat(timespec="seconds"), week_start.isoformat(), export_text),
    )
    order_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO order_items (order_id, name, quantity, unit, category) VALUES (?, ?, ?, ?, ?)",
        [(order_id, name, qty, unit, cat) for name, qty, unit, cat in items],
    )
    return order_id


def list_orders(conn: sqlite3.Connection, limit: int = 10) -> list[Order]:
    rows = conn.execute(
        "SELECT o.id, o.ordered_at, o.week_start, o.export_text, COUNT(i.id) AS item_count "
        "FROM orders o LEFT JOIN order_items i ON i.order_id = o.id "
        "GROUP BY o.id ORDER BY o.ordered_at DESC, o.id DESC LIMIT ?",
        (limit,),
    )
    return [
        Order(
            id=r["id"],
            ordered_at=datetime.fromisoformat(r["ordered_at"]),
            week_start=date.fromisoformat(r["week_start"]),
            export_text=r["export_text"],
            item_count=r["item_count"],
        )
        for r in rows
    ]


def delete_order(conn: sqlite3.Connection, order_id: int) -> None:
    conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))


def items_since(conn: sqlite3.Connection, since: datetime) -> list[OrderItem]:
    rows = conn.execute(
        "SELECT i.name, i.quantity, i.unit, i.category, o.ordered_at "
        "FROM order_items i JOIN orders o ON o.id = i.order_id "
        "WHERE o.ordered_at >= ? ORDER BY o.ordered_at DESC",
        (since.isoformat(timespec="seconds"),),
    )
    return [
        OrderItem(r["name"], r["quantity"], r["unit"], r["category"], datetime.fromisoformat(r["ordered_at"]))
        for r in rows
    ]


# --- Fridge checklist ("Mám doma") ---------------------------------------------------------

def in_fridge_keys(conn: sqlite3.Connection, week_start: date) -> set[str]:
    rows = conn.execute(
        "SELECT ingredient_key FROM shopping_checks WHERE week_start = ? AND in_fridge = 1",
        (week_start.isoformat(),),
    )
    return {r[0] for r in rows}


def set_in_fridge(conn: sqlite3.Connection, week_start: date, key: str, in_fridge: bool) -> None:
    conn.execute(
        "INSERT INTO shopping_checks (week_start, ingredient_key, in_fridge) VALUES (?, ?, ?) "
        "ON CONFLICT (week_start, ingredient_key) DO UPDATE SET in_fridge = excluded.in_fridge",
        (week_start.isoformat(), key, int(in_fridge)),
    )
