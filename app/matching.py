"""Product matching: which APPROVED Ocean Air products suit this partner.

Deterministic and explainable: region overlap with what the partner already
sells, and category affinity with their business type. Draft products never
appear. Each match stores its reasons so the draft and the reviewer can see why.
"""
from __future__ import annotations

import json
import sqlite3

from .db import transaction, utcnow

COUNTRY_REGION = {"AE": "uae", "EG": "egypt", "MA": "morocco", "HR": "croatia", "OM": "oman",
                  "QA": "qatar", "SA": "saudi"}

# Which product categories each partner type usually sells (weight 0-3).
AFFINITY: dict[str, dict[str, int]] = {
    "tour_operator": {"multiday": 3, "desert": 2, "cultural": 2, "city_tour": 1, "dining": 1},
    "dmc": {"desert": 2, "city_tour": 2, "cultural": 2, "dining": 2, "transfer": 2, "multiday": 1},
    "travel_agency": {"multiday": 3, "desert": 2, "city_tour": 2, "cultural": 1, "dining": 1},
    "corporate_travel": {"dining": 3, "desert": 2, "city_tour": 2, "cultural": 1},
    "events_mice": {"dining": 3, "desert": 3, "cultural": 2, "city_tour": 1},
    "cruise_shore": {"city_tour": 3, "cultural": 2, "desert": 1, "dining": 1},
    "concierge": {"dining": 3, "desert": 2, "adventure": 2, "water": 2, "city_tour": 1},
    "hotel_resort": {"desert": 3, "city_tour": 2, "dining": 2, "water": 2, "adventure": 1},
}


def match_company(conn: sqlite3.Connection, company_id: int, top: int = 6) -> list[dict]:
    c = conn.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
    regions = set(json.loads(c["destinations_of_interest"] or "[]"))
    affinity = AFFINITY.get(c["company_type_code"] or "", {})
    rows = conn.execute("SELECT p.id, p.title, p.kind, p.category_code, d.name AS destination,"
                        " d.country_iso2 FROM products p JOIN destinations d ON d.id=p.destination_id"
                        " WHERE p.status='approved'").fetchall()
    scored = []
    for p in rows:
        reasons, score = [], 0
        region = COUNTRY_REGION.get(p["country_iso2"])
        if region in regions:
            score += 4
            reasons.append(f"They already sell {region.upper() if region == 'uae' else region.title()}")
        elif not regions:
            score += 1
            reasons.append("Destinations unknown yet")
        else:
            reasons.append("Cross-sell: a destination they do not sell yet")
        aff = affinity.get(p["category_code"] or "", 0)
        if aff:
            score += aff
            reasons.append(f"{p['category_code']} suits a {c['company_type_code']}")
        if score >= 3:
            scored.append({"product_id": p["id"], "title": p["title"], "destination": p["destination"],
                           "score": score, "reasons": reasons})
    scored.sort(key=lambda m: (-m["score"], m["title"]))
    best = scored[:top]
    with transaction(conn):
        conn.execute("DELETE FROM product_matches WHERE company_id=?", (company_id,))
        for m in best:
            conn.execute("INSERT INTO product_matches VALUES (?,?,?,?,?)",
                         (company_id, m["product_id"], m["score"], json.dumps(m["reasons"]), utcnow()))
    return best


def approved_restaurants(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT r.*, d.name AS destination FROM restaurants r JOIN destinations d"
                        " ON d.id=r.destination_id WHERE r.status='approved'").fetchall()


def stored_matches(conn: sqlite3.Connection, company_id: int) -> list[dict]:
    return [{"product_id": r["product_id"], "title": r["title"], "score": r["score"],
             "reasons": json.loads(r["reasons_json"])}
            for r in conn.execute("SELECT pm.*, p.title FROM product_matches pm JOIN products p ON"
                                  " p.id=pm.product_id AND p.status='approved' WHERE pm.company_id=?"
                                  " ORDER BY pm.score DESC", (company_id,))]
