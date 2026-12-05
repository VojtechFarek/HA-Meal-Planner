from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from ..schemas import AdvancePrep, Ingredient, Recipe, RecipeContent, RecipeIn

_COLUMNS = (
    "id, title, meal_type, servings, prep_time_mins, cook_time_mins, protein_per_serving_g, "
    "calories_per_serving, main_protein, tags_json, batch_friendly, portable, instructions, "
    "advance_prep_json, notes, rating, is_favorite, status, source, created_at, updated_at, hidden, "
    "also_meal_types_json"
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_values(data: RecipeContent) -> dict:
    values = {
        "title": data.title,
        "meal_type": data.meal_type,
        "servings": data.servings,
        "prep_time_mins": data.prep_time_mins,
        "cook_time_mins": data.cook_time_mins,
        "protein_per_serving_g": data.protein_per_serving_g,
        "calories_per_serving": data.calories_per_serving,
        "main_protein": data.main_protein,
        "tags_json": json.dumps(data.tags, ensure_ascii=False),
        "batch_friendly": int(data.batch_friendly),
        "portable": int(data.portable),
        "instructions": data.instructions,
        "advance_prep_json": json.dumps(
            [p.model_dump() for p in data.advance_prep], ensure_ascii=False
        ),
    }
    if isinstance(data, RecipeIn):
        values.update(
            notes=data.notes, rating=data.rating, is_favorite=int(data.is_favorite),
            also_meal_types_json=json.dumps(list(data.also_meal_types)),
        )
    return values


def _write_ingredients(conn: sqlite3.Connection, recipe_id: int, ingredients: Iterable[Ingredient]) -> None:
    conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
    conn.executemany(
        "INSERT INTO recipe_ingredients (recipe_id, position, name, quantity, unit, category, source_text) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (recipe_id, pos, i.name, i.quantity, i.unit, i.category, getattr(i, "source_text", "") or "")
            for pos, i in enumerate(ingredients)
        ],
    )


def create(
    conn: sqlite3.Connection,
    data: RecipeContent,
    *,
    status: str,
    source: str,
    now: Optional[str] = None,
) -> int:
    now = now or now_iso()
    values = _row_values(data)
    values.update(status=status, source=source, created_at=now, updated_at=now)
    cols = ", ".join(values)
    marks = ", ".join(f":{k}" for k in values)
    cur = conn.execute(f"INSERT INTO recipes ({cols}) VALUES ({marks})", values)
    recipe_id = cur.lastrowid
    _write_ingredients(conn, recipe_id, data.ingredients)
    return recipe_id


def update(conn: sqlite3.Connection, recipe_id: int, data: RecipeIn) -> None:
    values = _row_values(data)
    values["updated_at"] = now_iso()
    assignments = ", ".join(f"{k} = :{k}" for k in values)
    cur = conn.execute(f"UPDATE recipes SET {assignments} WHERE id = :id", {**values, "id": recipe_id})
    if cur.rowcount != 1:
        raise LookupError(f"recipe {recipe_id} not found")
    _write_ingredients(conn, recipe_id, data.ingredients)


def set_status(conn: sqlite3.Connection, recipe_id: int, status: str) -> None:
    conn.execute(
        "UPDATE recipes SET status = ?, updated_at = ? WHERE id = ?", (status, now_iso(), recipe_id)
    )


def set_rating(conn: sqlite3.Connection, recipe_id: int, rating: Optional[int]) -> None:
    if rating is not None and not 1 <= rating <= 5:
        raise ValueError("rating must be 1-5")
    conn.execute(
        "UPDATE recipes SET rating = ?, updated_at = ? WHERE id = ?", (rating, now_iso(), recipe_id)
    )


def set_favorite(conn: sqlite3.Connection, recipe_id: int, favorite: bool) -> None:
    conn.execute(
        "UPDATE recipes SET is_favorite = ?, updated_at = ? WHERE id = ?", (int(favorite), now_iso(), recipe_id)
    )


def set_hidden(conn: sqlite3.Connection, recipe_id: int, hidden: bool) -> None:
    conn.execute(
        "UPDATE recipes SET hidden = ?, updated_at = ? WHERE id = ?", (int(hidden), now_iso(), recipe_id)
    )


def delete(conn: sqlite3.Connection, recipe_id: int) -> None:
    conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))


def count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM recipes").fetchone()[0]


def titles(conn: sqlite3.Connection) -> list[str]:
    return [row[0] for row in conn.execute("SELECT title FROM recipes ORDER BY title")]


def _hydrate(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[Recipe]:
    if not rows:
        return []
    ids = [row["id"] for row in rows]
    by_recipe: dict[int, list[dict]] = {i: [] for i in ids}
    marks = ", ".join("?" for _ in ids)
    for ing in conn.execute(
        f"SELECT recipe_id, name, quantity, unit, category, source_text FROM recipe_ingredients "
        f"WHERE recipe_id IN ({marks}) ORDER BY recipe_id, position",
        ids,
    ):
        by_recipe[ing["recipe_id"]].append(
            {"name": ing["name"], "quantity": ing["quantity"], "unit": ing["unit"], "category": ing["category"],
             "source_text": ing["source_text"]}
        )
    recipes = []
    for row in rows:
        data = dict(row)
        data["tags"] = json.loads(data.pop("tags_json"))
        data["also_meal_types"] = json.loads(data.pop("also_meal_types_json") or "[]")
        data["advance_prep"] = json.loads(data.pop("advance_prep_json"))
        data["batch_friendly"] = bool(data["batch_friendly"])
        data["is_favorite"] = bool(data["is_favorite"])
        data["portable"] = bool(data["portable"])
        data["hidden"] = bool(data["hidden"])
        data["ingredients"] = [Ingredient.model_construct(**i) for i in by_recipe[row["id"]]]
        data["advance_prep"] = [AdvancePrep.model_construct(**p) for p in data["advance_prep"]]
        # Trust the DB and skip re-validation: an old row must never break a page.
        recipes.append(Recipe.model_construct(**data))
    return recipes


def get(conn: sqlite3.Connection, recipe_id: int) -> Optional[Recipe]:
    rows = conn.execute(f"SELECT {_COLUMNS} FROM recipes WHERE id = ?", (recipe_id,)).fetchall()
    found = _hydrate(conn, rows)
    return found[0] if found else None


def get_many(conn: sqlite3.Connection, recipe_ids: Iterable[int]) -> dict[int, Recipe]:
    ids = sorted({i for i in recipe_ids if i is not None})
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    rows = conn.execute(f"SELECT {_COLUMNS} FROM recipes WHERE id IN ({marks})", ids).fetchall()
    return {r.id: r for r in _hydrate(conn, rows)}


def list_recipes(
    conn: sqlite3.Connection,
    *,
    meal_type: Optional[str] = None,
    status: Optional[str] = None,
) -> list[Recipe]:
    where, params = [], []
    if meal_type:
        where.append("(meal_type = ? OR EXISTS (SELECT 1 FROM json_each(also_meal_types_json) WHERE value = ?))")
        params.extend([meal_type, meal_type])
    if status:
        where.append("status = ?")
        params.append(status)
    sql = f"SELECT {_COLUMNS} FROM recipes"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY title COLLATE NOCASE, id"
    return _hydrate(conn, conn.execute(sql, params).fetchall())


def delete_stale_drafts(conn: sqlite3.Connection, *, max_age_days: int = 14, now: Optional[datetime] = None) -> int:
    """Delete drafts older than max_age_days that no meal slot references."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=max_age_days)).isoformat(timespec="seconds")
    cur = conn.execute(
        "DELETE FROM recipes WHERE status = 'draft' AND created_at < ? "
        "AND id NOT IN (SELECT recipe_id FROM meal_slots WHERE recipe_id IS NOT NULL)",
        (cutoff,),
    )
    return cur.rowcount
