"""Database backups with SQLite's online backup API (safe while the app runs).

Backups go to backups/ (ignored by Git, because they hold business data).
Keep a copy off the server too: the deployment guide schedules this daily.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import BACKUP_DIR, Settings


def backup(settings: Settings, conn: sqlite3.Connection, keep: int = 30,
           folder: Path = BACKUP_DIR) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = folder / f"oceanair_{settings.app_env}_{stamp}.sqlite3"
    dest = sqlite3.connect(str(target))
    try:
        conn.backup(dest)
    finally:
        dest.close()
    old = sorted(folder.glob(f"oceanair_{settings.app_env}_*.sqlite3"))[:-keep]
    for p in old:
        p.unlink()
    return target
