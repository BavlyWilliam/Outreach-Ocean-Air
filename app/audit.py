"""Append-only audit log. Every security-relevant or business action is
recorded with who did it, when, and to what. The table refuses UPDATE and
DELETE at the database level."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .db import utcnow

# Keys that must never be written to the audit log, even by mistake.
_REDACT = {"password", "token", "session_id", "api_key", "secret"}


def log(
    conn: sqlite3.Connection,
    action: str,
    *,
    actor_user_id: int | None,
    environment: str,
    entity_type: str | None = None,
    entity_id: Any = None,
    details: dict[str, Any] | None = None,
) -> None:
    safe = {k: ("[redacted]" if k.lower() in _REDACT else v) for k, v in (details or {}).items()}
    conn.execute(
        "INSERT INTO audit_log (occurred_at, environment, actor_user_id, action,"
        " entity_type, entity_id, details_json) VALUES (?,?,?,?,?,?,?)",
        (utcnow(), environment, actor_user_id, action, entity_type,
         None if entity_id is None else str(entity_id),
         json.dumps(safe, ensure_ascii=False, default=str)),
    )


def recent(conn: sqlite3.Connection, limit: int = 200) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT a.*, u.email AS actor_email FROM audit_log a"
        " LEFT JOIN users u ON u.id = a.actor_user_id"
        " ORDER BY a.id DESC LIMIT ?", (limit,),
    ).fetchall()
