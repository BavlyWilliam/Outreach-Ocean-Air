"""Opportunities (bulk / partner deals) and bookings.

An opportunity is a potential deal with a partner (e.g. "40 groups a year to
Egypt"). Bookings record business actually done, for revenue reporting.
Recording a booking is internal; any confirmation sent to the partner is a
message of kind 'booking_confirmation' and goes through owner approval.
"""
from __future__ import annotations

import sqlite3
from datetime import date

from pydantic import BaseModel, Field

from . import audit
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .leads import get_company, log_interaction
from .pricing import to_minor
from .rbac import Perm

STAGES = ("prospecting", "qualified", "proposal", "negotiation", "won", "lost")


class DealError(ValueError):
    pass


class OpportunityIn(BaseModel):
    company_id: int
    title: str = Field(min_length=3, max_length=200)
    stage: str = "prospecting"
    estimated_value: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    expected_volume: str = Field(default="", max_length=200)
    owner_user_id: int | None = None


def create_opportunity(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                       data: OpportunityIn) -> int:
    actor.require(Perm.LEADS_EDIT)
    company = get_company(conn, actor, data.company_id)
    if data.stage not in STAGES:
        raise DealError(f"Stage must be one of {STAGES}")
    with transaction(conn):
        now = utcnow()
        oid = conn.execute(
            "INSERT INTO opportunities (company_id, title, stage, estimated_value_minor, currency,"
            " expected_volume, owner_user_id, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (data.company_id, data.title, data.stage,
             None if data.estimated_value is None else to_minor(data.estimated_value), data.currency,
             data.expected_volume, data.owner_user_id or company["assigned_user_id"] or actor.id,
             actor.id, now, now)).lastrowid
        audit.log(conn, "opportunity.created", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="opportunity", entity_id=oid, details={"company_id": data.company_id})
    return oid


def set_stage(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, opportunity_id: int,
              stage: str, lost_reason: str | None = None) -> None:
    actor.require(Perm.LEADS_EDIT)
    if stage not in STAGES:
        raise DealError(f"Stage must be one of {STAGES}")
    if stage == "lost" and not (lost_reason or "").strip():
        raise DealError("Say why the opportunity was lost: it is what improves targeting.")
    with transaction(conn):
        o = conn.execute("SELECT * FROM opportunities WHERE id=?", (opportunity_id,)).fetchone()
        now = utcnow()
        conn.execute("UPDATE opportunities SET stage=?, lost_reason=?, closed_at=?, updated_at=? WHERE id=?",
                     (stage, lost_reason, now if stage in ("won", "lost") else None, now, opportunity_id))
        if stage == "won":
            conn.execute("UPDATE companies SET status='partner', updated_at=? WHERE id=?", (now, o["company_id"]))
        elif stage in ("proposal", "negotiation"):
            conn.execute("UPDATE companies SET status='negotiating', updated_at=? WHERE id=? AND status IN"
                         " ('new','researching','qualified','contacted','replied')", (now, o["company_id"]))
        log_interaction(conn, settings, actor, company_id=o["company_id"], channel="note", direction="internal",
                        body=f"Opportunity '{o['title']}' moved to {stage}." + (f" Reason: {lost_reason}"
                                                                              if lost_reason else ""),
                        in_transaction=True)
        audit.log(conn, "opportunity.stage", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="opportunity", entity_id=opportunity_id, details={"stage": stage})


class BookingIn(BaseModel):
    company_id: int
    opportunity_id: int | None = None
    quote_id: int | None = None
    product_id: int | None = None
    travel_date: date | None = None
    pax: int | None = Field(default=None, gt=0)
    amount: float = Field(ge=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    status: str = "requested"
    reference: str | None = Field(default=None, max_length=80)
    notes: str = Field(default="", max_length=1000)


def record_booking(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, data: BookingIn) -> int:
    actor.require(Perm.BOOKINGS_EDIT)
    get_company(conn, actor, data.company_id)
    if data.status not in ("requested", "confirmed", "cancelled"):
        raise DealError("Status must be requested, confirmed or cancelled.")
    with transaction(conn):
        now = utcnow()
        bid = conn.execute(
            "INSERT INTO bookings (company_id, opportunity_id, quote_id, product_id, travel_date, pax,"
            " amount_minor, currency, status, reference, notes, recorded_by, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (data.company_id, data.opportunity_id, data.quote_id, data.product_id,
             data.travel_date.isoformat() if data.travel_date else None, data.pax, to_minor(data.amount),
             data.currency, data.status, data.reference, data.notes, actor.id, now, now)).lastrowid
        log_interaction(conn, settings, actor, company_id=data.company_id, channel="note",
                        direction="internal", body=f"Booking recorded: {data.currency} {data.amount:,.2f}"
                        f" ({data.status}).", in_transaction=True)
        audit.log(conn, "booking.recorded", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="booking", entity_id=bid,
                  details={"company_id": data.company_id, "amount": data.amount, "currency": data.currency})
    return bid


def set_booking_status(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, booking_id: int,
                       status: str) -> None:
    actor.require(Perm.BOOKINGS_EDIT)
    if status not in ("requested", "confirmed", "cancelled"):
        raise DealError("Status must be requested, confirmed or cancelled.")
    with transaction(conn):
        conn.execute("UPDATE bookings SET status=?, updated_at=? WHERE id=?", (status, utcnow(), booking_id))
        audit.log(conn, "booking.status", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="booking", entity_id=booking_id, details={"status": status})
