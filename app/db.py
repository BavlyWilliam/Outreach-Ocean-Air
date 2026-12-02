"""SQLite connection and schema migrations.

Migrations are plain .sql files in app/migrations, applied in name order and
recorded in schema_migrations, so every copy of the database (dev, test,
prod) can be brought to the same structure safely and repeatably.
Keeping SQL standard (no SQLite-only tricks in business logic) keeps a later
move to PostgreSQL realistic.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None)  # we control transactions
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """All-or-nothing block: commits on success, rolls back on any error."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Apply any migrations not yet applied. Returns the names applied."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    done = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
    applied: list[str] = []
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if f.name in done:
            continue
        sql = f.read_text(encoding="utf-8")
        # Table rebuilds (SQLite's documented procedure) need foreign keys off, which
        # can only be switched outside a transaction. Integrity is checked before
        # enforcement is switched back on; any violation undoes nothing silently.
        fk_off = sql.lstrip().startswith("-- requires: foreign_keys_off")
        if fk_off:
            conn.execute("PRAGMA foreign_keys = OFF")
        try:
            # executescript commits implicitly, so wrap the file in its own transaction.
            conn.executescript(
                "BEGIN;\n" + sql + "\nINSERT INTO schema_migrations VALUES "
                f"('{f.name}', '{utcnow()}');\nCOMMIT;"
            )
        finally:
            if fk_off:
                problems = conn.execute("PRAGMA foreign_key_check").fetchall()
                conn.execute("PRAGMA foreign_keys = ON")
                if problems:
                    raise RuntimeError(f"Migration {f.name} left broken references: {problems[:5]}")
        applied.append(f.name)
    return applied
