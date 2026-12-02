"""Import reviewed catalogue data from a JSON file.

A file may hold "products" (e.g. morocco_collection_2026_27.json, read from the
PDF) and/or "restaurants" (e.g. al_khayma_heritage_dubai.json, copied from a
JavaScript-only website that the importer cannot fetch itself).
Everything becomes a draft. Re-importing the same file does not duplicate:
products are matched on title + destination + source; restaurants on name.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .. import catalogue
from ..auth import CurrentUser
from ..config import Settings


def import_file(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                path: Path) -> dict[str, int]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    counts = {"created": 0, "updated": 0, "reopened": 0, "unchanged": 0}
    for raw in data.get("products", []):
        item = catalogue.ProductIn(**raw)
        existing = conn.execute(
            "SELECT p.id FROM products p JOIN destinations d ON d.id = p.destination_id"
            " WHERE p.title=? AND d.slug=? AND p.source_type=?",
            (item.title, item.destination_slug, item.source_type)).fetchone()
        if not existing:
            catalogue.create_product(conn, settings, actor, item)
            counts["created"] += 1
        else:
            counts[catalogue.update_product(conn, settings, actor, existing["id"], item)] += 1
    restaurants = data.get("restaurants", [])
    for raw in restaurants:
        catalogue.upsert_restaurant(conn, settings, actor, catalogue.RestaurantIn(**raw))
    if restaurants:
        counts["restaurants"] = len(restaurants)
    return counts
