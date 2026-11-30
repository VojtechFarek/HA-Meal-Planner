"""Order history and "recently ordered" warnings (SPEC §7.6, §7.7)."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Iterable, Mapping, Sequence

from ..normalize import normalize_name
from ..repositories import orders as orders_repo
from ..repositories.orders import OrderItem
from .shopping import ShoppingLine, format_quantity


def now_local() -> datetime:
    """Local time with offset, so 'days ago' follows the household's calendar."""
    return datetime.now().astimezone()


def days_ago_text(days: int) -> str:
    if days <= 0:
        return "dnes"
    if days == 1:
        return "před 1 dnem"
    return f"před {days} dny"


def attach_warnings(
    lines: Iterable[ShoppingLine],
    recent: Sequence[OrderItem],
    windows: Mapping[str, int],
    today: date,
) -> None:
    """Set `line.warning` when the same item was ordered within its category's window.
    `recent` must be newest first."""
    latest: dict[str, OrderItem] = {}
    for item in recent:
        latest.setdefault(normalize_name(item.name), item)
    for line in lines:
        item = latest.get(line.normalized_name)
        if item is None:
            continue
        days = (today - item.ordered_at.date()).days
        if days <= windows.get(line.category, 0):
            line.warning = (
                f"Objednáno {format_quantity(item.quantity, item.unit)} {days_ago_text(days)} — zkontroluj lednici."
            )


def recent_items(conn: sqlite3.Connection, windows: Mapping[str, int], now: datetime) -> list[OrderItem]:
    longest = max(windows.values(), default=0)
    since = (now - timedelta(days=longest + 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return orders_repo.items_since(conn, since)


def mark_ordered(
    conn: sqlite3.Connection,
    week_start: date,
    lines: Iterable[ShoppingLine],
    export: str,
    now: datetime,
) -> int:
    """Log the exported lines (not the 'Mám doma' ones) with their final quantities."""
    items = [(l.name, l.final_quantity, l.unit, l.category) for l in lines if not l.in_fridge]
    return orders_repo.create_order(conn, now, week_start, export, items)
