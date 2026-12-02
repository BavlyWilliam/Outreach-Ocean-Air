"""Creative assets for emails (banners made in PhotoCraft, assets/email/*.jpg).

Registered from assets/email/manifest.json as DRAFTS; only the System Owner
(assets.approve) approves them; only approved assets can be attached to
messages. Archiving an asset makes any unsent message that uses it unsendable.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import audit
from .auth import CurrentUser
from .config import PROJECT_ROOT, Settings
from .db import transaction, utcnow
from .rbac import Perm

MANIFEST = PROJECT_ROOT / "assets" / "email" / "manifest.json"


def register_from_manifest(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                           path: Path = MANIFEST) -> dict:
    actor.require(Perm.CATALOGUE_EDIT)
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    counts = {"created": 0, "updated": 0}
    with transaction(conn):
        for a in data["assets"]:
            if not (PROJECT_ROOT / a["file"]).exists():
                raise FileNotFoundError(a["file"])
            row = conn.execute("SELECT id, file_path, alt_text, title FROM creative_assets WHERE slug=?",
                               (a["slug"],)).fetchone()
            vals = (a["title"], a["file"], a.get("language"), a.get("market"), json.dumps(a.get("regions", [])),
                    a.get("width"), a.get("height"), a.get("alt", ""), a.get("notes", ""))
            if row:
                changed = (row["file_path"], row["alt_text"], row["title"]) != (a["file"], a.get("alt", ""), a["title"])
                conn.execute("UPDATE creative_assets SET title=?, file_path=?, language_code=?, market_code=?,"
                             " destinations_json=?, width=?, height=?, alt_text=?, notes=?" +
                             (", status='draft', reviewed_by=NULL, reviewed_at=NULL" if changed else "") +
                             " WHERE id=?", (*vals, row["id"]))
                counts["updated"] += int(changed)
            else:
                conn.execute("INSERT INTO creative_assets (slug, title, file_path, language_code, market_code,"
                             " destinations_json, width, height, alt_text, notes, created_at)"
                             " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (a["slug"], *vals, utcnow()))
                counts["created"] += 1
        audit.log(conn, "assets.registered", actor_user_id=actor.id, environment=settings.app_env,
                  details=counts)
    return counts


def set_status(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, asset_id: int,
               status: str) -> None:
    actor.require(Perm.ASSETS_APPROVE if status == "approved" else Perm.CATALOGUE_EDIT)
    if status not in ("draft", "approved", "archived"):
        raise ValueError("Status must be draft, approved or archived.")
    with transaction(conn):
        now = utcnow()
        conn.execute("UPDATE creative_assets SET status=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                     (status, actor.id if status == "approved" else None,
                      now if status == "approved" else None, asset_id))
        conn.execute("INSERT INTO approval_events (entity_type, entity_id, action, actor_user_id, occurred_at)"
                     " VALUES ('asset',?,?,?,?)",
                     (asset_id, "approved" if status == "approved" else "invalidated", actor.id, now))
        audit.log(conn, f"asset.{status}", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="asset", entity_id=asset_id)


def list_assets(conn: sqlite3.Connection, status: str | None = None) -> list[sqlite3.Row]:
    sql = "SELECT * FROM creative_assets"
    return conn.execute(sql + (" WHERE status=?" if status else "") + " ORDER BY slug",
                        (status,) if status else ()).fetchall()
