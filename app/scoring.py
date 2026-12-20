"""Lead qualification and scoring: deterministic code, rules in config/scoring.yaml.

The AI's research is an input (business type, regions they sell), but the
decision is arithmetic anyone can read: every score stores its breakdown and
the version of the rules that produced it.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel

from . import audit
from .auth import CurrentUser
from .config import PROJECT_ROOT, Settings
from .db import transaction, utcnow
from .rbac import Perm

RULES_PATH = PROJECT_ROOT / "config" / "scoring.yaml"


class Rules(BaseModel):
    qualify_threshold: int
    gates: dict[str, bool | list[str]]
    weights: dict
    version: str


@lru_cache(maxsize=4)
def load_rules(path: Path = RULES_PATH) -> Rules:
    raw = path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    return Rules(**data, version=hashlib.sha256(raw.encode()).hexdigest()[:12])


def score_company(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser | None,
                  company_id: int, rules: Rules | None = None) -> dict:
    """Compute and store the score. Returns {'score', 'qualified', 'breakdown', 'gates'}."""
    if actor is not None:
        actor.require(Perm.LEADS_EDIT)
    rules = rules or load_rules()
    w = rules.weights
    c = conn.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
    contacts = conn.execute("SELECT * FROM contacts WHERE company_id=?", (company_id,)).fetchall()
    regions = json.loads(c["destinations_of_interest"] or "[]")
    social = conn.execute("SELECT COUNT(*) FROM social_profiles WHERE company_id=?", (company_id,)).fetchone()[0]
    research = conn.execute("SELECT is_travel_business, sells_outbound FROM company_research WHERE company_id=?"
                            " ORDER BY id DESC LIMIT 1", (company_id,)).fetchone()

    b: dict[str, int] = {}
    b["company_type"] = w["company_type"].get(c["company_type_code"] or "other", 0)
    b["region_overlap"] = min(len(set(regions)) * w["region_overlap_each"], w["region_overlap_max"])
    b["outbound_travel"] = w.get("outbound_travel", 0) if research and research["sells_outbound"] else 0
    named = any(ct["email"] and not ct["is_generic_address"] for ct in contacts)
    generic = any(ct["email"] and ct["is_generic_address"] for ct in contacts)
    b["named_contact"] = w["named_contact"] if named else 0
    b["generic_email"] = w["generic_email"] if generic and not named else 0
    b["phone"] = w["phone"] if c["phone"] or any(ct["phone_e164"] for ct in contacts) else 0
    b["language_supported"] = w["language_supported"] if c["preferred_language"] in ("es", "it", "en", "ar", "pt") else 0
    b["market"] = w["market"].get(c["market_code"] or "", 0)
    b["size"] = w["size"].get(c["size_hint"] or "unknown", 0)
    b["social_presence"] = w["social_presence"] if social else 0
    score = max(0, min(100, sum(b.values())))

    gates = {}
    if rules.gates.get("needs_website"):
        gates["has_website"] = bool(c["domain"])
    if rules.gates.get("needs_email_or_phone"):
        gates["reachable"] = bool(named or generic or b["phone"])
    gates["contactable"] = c["status"] != "do_not_contact"
    if research is not None and research["is_travel_business"] is not None:
        if rules.gates.get("needs_travel_business"):
            gates["travel_business"] = bool(research["is_travel_business"])
        if c["market_code"] in (rules.gates.get("needs_outbound_in_markets") or []):
            gates["sells_abroad_or_our_regions"] = bool(research["sells_outbound"] or regions)
    qualified = all(gates.values()) and score >= rules.qualify_threshold

    result = {"score": score, "qualified": qualified, "breakdown": b, "gates": gates,
              "rules_version": rules.version, "threshold": rules.qualify_threshold}
    with transaction(conn):
        new_status = c["status"]
        if c["status"] in ("new", "researching", "qualified", "not_fit"):
            new_status = "qualified" if qualified else "not_fit"
        conn.execute("UPDATE companies SET score=?, score_json=?, status=?, updated_at=? WHERE id=?",
                     (score, json.dumps(result), new_status, utcnow(), company_id))
        audit.log(conn, "company.scored", actor_user_id=actor.id if actor else None,
                  environment=settings.app_env, entity_type="company", entity_id=company_id,
                  details={"score": score, "qualified": qualified, "rules": rules.version})
    return result
