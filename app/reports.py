"""Sales reporting: plain SQL over the recorded data.

Breakdowns by country, market, language, assigned user, lead source and
channel. Rates always come with their counts, because small numbers mislead.
  reply rate      = companies with an inbound non-auto reply / companies contacted
  qualified rate  = qualified-or-further companies / researched companies
  conversion rate = companies with a won opportunity or confirmed booking / contacted
Market views: ES_LATAM (Spanish-speaking), IT (Italy), UAE, BR (Brazil, from 2026-12-20), plus consolidated.
"""
from __future__ import annotations

import sqlite3

from .auth import CurrentUser
from .rbac import Perm

DIMENSIONS = {
    "market": "coalesce(c.market_code, '(none)')",
    "country": "coalesce(c.country_iso2, '(none)')",
    "language": "coalesce(c.preferred_language, '(none)')",
    "assigned_user": "coalesce(u.full_name, '(unassigned)')",
    "lead_source": "c.lead_source",
}
PROGRESSED = ("qualified", "contacted", "replied", "negotiating", "partner")


def funnel(conn: sqlite3.Connection, actor: CurrentUser, by: str = "market",
           market: str | None = None) -> list[dict]:
    actor.require(Perm.REPORTS_VIEW)
    if by not in DIMENSIONS:
        raise ValueError(f"by must be one of {list(DIMENSIONS)}")
    dim = DIMENSIONS[by]
    where, args = ("WHERE c.market_code=?", [market]) if market else ("", [])
    rows = conn.execute(f"""
        SELECT {dim} AS grp,
          COUNT(*) AS leads,
          SUM(c.research_status='done') AS researched,
          SUM(c.status IN {PROGRESSED} OR c.status='do_not_contact' AND EXISTS
              (SELECT 1 FROM messages m WHERE m.company_id=c.id AND m.status='sent')) AS qualified,
          SUM(EXISTS (SELECT 1 FROM messages m WHERE m.company_id=c.id AND m.status='sent')) AS contacted,
          SUM(EXISTS (SELECT 1 FROM interactions i WHERE i.company_id=c.id AND i.direction='inbound'
              AND coalesce(i.classification,'') NOT IN ('out_of_office','bounce'))) AS replied,
          SUM(EXISTS (SELECT 1 FROM opportunities o WHERE o.company_id=c.id AND o.stage='won')
              OR EXISTS (SELECT 1 FROM bookings b WHERE b.company_id=c.id AND b.status='confirmed')) AS converted,
          (SELECT COUNT(*) FROM bookings b JOIN companies c2 ON c2.id=b.company_id
              LEFT JOIN users u2 ON u2.id=c2.assigned_user_id
              WHERE b.status='confirmed' AND {dim.replace('c.', 'c2.').replace('u.', 'u2.')} = {dim}) AS bookings
        FROM companies c LEFT JOIN users u ON u.id=c.assigned_user_id {where}
        GROUP BY grp ORDER BY leads DESC""", args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["reply_rate"] = _rate(d["replied"], d["contacted"])
        d["qualified_rate"] = _rate(d["qualified"], d["researched"])
        d["conversion_rate"] = _rate(d["converted"], d["contacted"])
        out.append(d)
    return out


def _rate(n: int | None, d: int | None) -> str:
    n, d = n or 0, d or 0
    return f"{100 * n / d:.0f}% ({n}/{d})" if d else "– (0)"


def by_channel(conn: sqlite3.Connection, actor: CurrentUser, market: str | None = None) -> list[dict]:
    actor.require(Perm.REPORTS_VIEW)
    where, args = (" AND c.market_code=?", [market]) if market else ("", [])
    rows = conn.execute(f"""
        SELECT m.channel, COUNT(*) AS sent,
          SUM(EXISTS (SELECT 1 FROM interactions i WHERE i.company_id=m.company_id AND i.direction='inbound'
              AND i.occurred_at>=m.sent_at AND coalesce(i.classification,'') NOT IN ('out_of_office','bounce')))
              AS replied
        FROM messages m JOIN companies c ON c.id=m.company_id
        WHERE m.status='sent' AND m.kind IN ('first_contact','follow_up'){where}
        GROUP BY m.channel""", args).fetchall()
    return [{**dict(r), "reply_rate": _rate(r["replied"], r["sent"])} for r in rows]


def revenue(conn: sqlite3.Connection, actor: CurrentUser, by: str = "market",
            market: str | None = None) -> list[dict]:
    actor.require(Perm.REPORTS_VIEW)
    dim = DIMENSIONS.get(by)
    if not dim:
        raise ValueError(f"by must be one of {list(DIMENSIONS)}")
    where, args = (" AND c.market_code=?", [market]) if market else ("", [])
    return [dict(r) for r in conn.execute(f"""
        SELECT {dim} AS grp, b.currency, COUNT(*) AS bookings, SUM(coalesce(b.pax,0)) AS pax,
               printf('%.2f', SUM(b.amount_minor)/100.0) AS revenue
        FROM bookings b JOIN companies c ON c.id=b.company_id LEFT JOIN users u ON u.id=c.assigned_user_id
        WHERE b.status='confirmed'{where} GROUP BY grp, b.currency ORDER BY SUM(b.amount_minor) DESC""", args)]


def pipeline(conn: sqlite3.Connection, actor: CurrentUser, market: str | None = None) -> list[dict]:
    actor.require(Perm.REPORTS_VIEW)
    where, args = ("WHERE c.market_code=?", [market]) if market else ("", [])
    return [dict(r) for r in conn.execute(f"""
        SELECT c.status, COUNT(*) AS companies FROM companies c {where}
        GROUP BY c.status ORDER BY CASE c.status WHEN 'new' THEN 1 WHEN 'researching' THEN 2
          WHEN 'qualified' THEN 3 WHEN 'contacted' THEN 4 WHEN 'replied' THEN 5 WHEN 'negotiating' THEN 6
          WHEN 'partner' THEN 7 ELSE 9 END""", args)]


def opportunities_summary(conn: sqlite3.Connection, actor: CurrentUser, market: str | None = None) -> list[dict]:
    actor.require(Perm.REPORTS_VIEW)
    where, args = ("WHERE c.market_code=?", [market]) if market else ("", [])
    return [dict(r) for r in conn.execute(f"""
        SELECT o.stage, COUNT(*) AS opportunities, o.currency,
               printf('%.2f', SUM(coalesce(o.estimated_value_minor,0))/100.0) AS estimated_value
        FROM opportunities o JOIN companies c ON c.id=o.company_id {where}
        GROUP BY o.stage, o.currency""", args)]
