"""SQLite connection handling, migrations runner and first-boot seeding."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from pydantic import TypeAdapter

from .repositories import recipes as recipes_repo
from .schemas import RecipeIn

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
SEED_RECIPES_FILE = Path(__file__).resolve().parent / "seed" / "recipes.json"

_MIGRATION_RE = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")


class Database:
    """Opens short-lived connections. SQLite connections are cheap, and this
    keeps threads (FastAPI's threadpool) from sharing one."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """A connection whose work is committed on success, rolled back on error."""
        conn = self.connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()


def _migrations() -> list[tuple[int, Path]]:
    found = []
    for path in MIGRATIONS_DIR.glob("*.sql"):
        match = _MIGRATION_RE.match(path.name)
        if not match:
            raise RuntimeError(f"Bad migration file name: {path.name}")
        found.append((int(match.group(1)), path))
    found.sort()
    versions = [v for v, _ in found]
    if versions != list(range(1, len(versions) + 1)):
        raise RuntimeError(f"Migrations must be numbered 001, 002, ... without gaps: {versions}")
    return found


def current_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return row[0] or 0


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations, each atomically. Returns the resulting version.

    Foreign keys are off while migrating (table rebuilds would otherwise cascade
    deletes) and checked afterwards.
    """
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    conn.commit()
    version = current_version(conn)
    pending = [(n, p) for n, p in _migrations() if n > version]
    if not pending:
        return version
    fk_was_on = conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for number, path in pending:
            logger.info("Applying migration %s", path.name)
            sql = path.read_text(encoding="utf-8")
            try:
                conn.executescript(
                    f"BEGIN;\n{sql}\n;INSERT INTO schema_version (version) VALUES ({number});\nCOMMIT;"
                )
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            version = number
        problems = conn.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise RuntimeError(f"Foreign key check failed after migration: {problems[:5]}")
    finally:
        if fk_was_on:
            conn.execute("PRAGMA foreign_keys = ON")
    return version


def load_seed_recipes(path: Path = SEED_RECIPES_FILE) -> list[RecipeIn]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return TypeAdapter(list[RecipeIn]).validate_python(data)


SEEDED_TYPES_KEY = "_seeded_meal_types"
# Installs created before the marker existed got the original seed types.
_ORIGINAL_SEED_TYPES = ("breakfast", "snack", "main")


def seed_recipes(conn: sqlite3.Connection) -> int:
    """Insert seed recipes on first boot, and later only for meal types that were
    added to the seed file since (e.g. light dinners). Never re-adds a type, so
    recipes the user deleted stay deleted."""
    row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (SEEDED_TYPES_KEY,)).fetchone()
    if row is not None:
        done = set(json.loads(row[0]))
    elif recipes_repo.count(conn) > 0:
        done = set(_ORIGINAL_SEED_TYPES)
    else:
        done = set()
    seeds = load_seed_recipes()
    added = 0
    for recipe in seeds:
        if recipe.meal_type not in done:
            recipes_repo.create(conn, recipe, status="saved", source="seed")
            added += 1
    done |= {r.meal_type for r in seeds}
    conn.execute(
        "INSERT INTO settings (key, value_json) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value_json = excluded.value_json",
        (SEEDED_TYPES_KEY, json.dumps(sorted(done))),
    )
    if added:
        logger.info("Seeded %d recipes", added)
    return added


def init_db(path: Path) -> Database:
    """Create/upgrade the database and seed it on first boot."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = Database(path)
    conn = db.connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        migrate(conn)
        with conn:
            seed_recipes(conn)
    finally:
        conn.close()
    return db
