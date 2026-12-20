"""Quotations and discount approvals.

Rules enforced in this module (and backed by database CHECKs):
  * The base for any discount is the internal REFERENCE price (or this
    partner's negotiated partner price). A public website/menu price is never
    used as a B2B base and never shown as a partner price.
  * Discount % = (reference - partner price) / reference, in basis points
    (1500 = 15.00%), calculated by code, never typed in.
  * Up to and including 15%: discount.approve_standard (Operational Manager).
    Above 15%: discount.approve_high (VP). The System Owner has neither.
  * Nobody approves their own request (code and database).
  * A quotation cannot be submitted while any discount is pending, cannot be
    issued without quotes.approve, and any edit withdraws its approval and
    invalidates the discount requests of changed lines.
  * Every request records reference price, partner price, %, final price,
    currency, reason, requester, approver, approval time and validity.
"""
from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from pydantic import BaseModel, Field, field_validator

from . import audit
from . import language as lang
from .approvals import content_hash, quote_approval_refusal
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .leads import get_company, log_interaction
from .rbac import Perm, PermissionDenied

STANDARD_LIMIT_BP = 1500  # 15.00 %


class PricingError(ValueError):
    pass


def to_minor(amount: Decimal | str | float) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def fmt(minor: int | None, currency: str = "") -> str:
    return "" if minor is None else f"{currency} {minor / 100:,.2f}".strip()


def discount_bp(reference_minor: int, price_minor: int) -> int:
    if reference_minor <= 0 or price_minor >= reference_minor:
        return 0
    return int((Decimal(reference_minor - price_minor) * 10000 / Decimal(reference_minor))
               .quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def required_level(bp: int) -> str:
    return "standard" if bp <= STANDARD_LIMIT_BP else "high"


def reference_price(conn: sqlite3.Connection, product_id: int, currency: str, unit: str,
                    company_id: int) -> tuple[int, str] | None:
    """(amount, kind) of the B2B base price: a current partner price for this
    company first, else the internal reference price. Never a public price."""
    today = date.today().isoformat()
    for kind, extra, args in (("partner", " AND partner_company_id=?", [company_id]), ("reference", "", [])):
        row = conn.execute(
            "SELECT amount_minor FROM product_prices WHERE product_id=? AND price_type=? AND currency=?"
            " AND unit=? AND (valid_from IS NULL OR valid_from<=?) AND (valid_to IS NULL OR valid_to>=?)"
            + extra + " ORDER BY id DESC LIMIT 1",
            (product_id, kind, currency, unit, today, today, *args)).fetchone()
        if row:
            return row["amount_minor"], kind
    return None


class QuoteLineIn(BaseModel):
    product_id: int | None = None
    description: str = Field(min_length=3, max_length=300)
    quantity: int = Field(gt=0, le=100000)
    unit: str = "per_person"
    unit_price: Decimal = Field(ge=0)
    discount_reason: str = ""

    @field_validator("unit_price", mode="before")
    @classmethod
    def _amount(cls, v):
        return Decimal(str(v).replace(",", ""))


class QuoteIn(BaseModel):
    company_id: int
    contact_id: int | None = None
    opportunity_id: int | None = None
    language_code: str
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    valid_until: date
    notes: str = Field(default="", max_length=2000)
    lines: list[QuoteLineIn] = Field(min_length=1, max_length=60)

    @field_validator("valid_until")
    @classmethod
    def _future(cls, v: date) -> date:
        if v < date.today():
            raise ValueError("Quote validity must be today or later.")
        return v


def _quote_hash(conn, quote_id: int) -> str:
    q = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
    lines = [tuple(r) for r in conn.execute(
        "SELECT product_id, description, quantity, unit, unit_price_minor, discount_bp FROM quote_lines"
        " WHERE quote_id=? AND sort_order>=0 ORDER BY sort_order, id", (quote_id,))]
    return content_hash(q["company_id"], q["contact_id"], q["currency"], q["valid_until"], q["notes"],
                        q["language_code"], lines)


def _write_lines(conn, settings, actor: CurrentUser, quote_id: int, data: QuoteIn) -> None:
    total = 0
    for i, ln in enumerate(data.lines):
        price = to_minor(ln.unit_price)
        ref = None
        if ln.product_id is not None:
            p = conn.execute("SELECT status FROM products WHERE id=?", (ln.product_id,)).fetchone()
            if not p or p["status"] != "approved":
                raise PricingError(f"Product {ln.product_id} is not an approved catalogue product.")
            found = reference_price(conn, ln.product_id, data.currency, ln.unit, data.company_id)
            if not found:
                raise PricingError(f"Product {ln.product_id} has no {data.currency} reference price per "
                                   f"{ln.unit}. Add an internal reference price first (public prices "
                                   "are never used for B2B quotes).")
            ref = found[0]
        bp = discount_bp(ref, price) if ref else 0
        line_total = price * ln.quantity
        total += line_total
        lid = conn.execute(
            "INSERT INTO quote_lines (quote_id, product_id, description, quantity, unit,"
            " reference_price_minor, unit_price_minor, discount_bp, line_total_minor, sort_order)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (quote_id, ln.product_id, ln.description, ln.quantity, ln.unit, ref, price, bp,
             line_total, i)).lastrowid
        if bp > 0:
            if len(ln.discount_reason.strip()) < 5:
                raise PricingError(f"Line '{ln.description}': a discount of {bp / 100:.2f}% needs a reason.")
            conn.execute(
                "INSERT INTO discount_requests (quote_id, quote_line_id, company_id, product_id, currency,"
                " reference_price_minor, partner_price_minor, discount_bp, final_price_minor, reason,"
                " required_level, requested_by, requested_at, valid_until)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (quote_id, lid, data.company_id, ln.product_id, data.currency, ref, price, bp,
                 line_total, ln.discount_reason.strip(), required_level(bp), actor.id, utcnow(),
                 data.valid_until.isoformat()))
            audit.log(conn, "discount.requested", actor_user_id=actor.id, environment=settings.app_env,
                      entity_type="quote", entity_id=quote_id,
                      details={"line": lid, "discount_pct": f"{bp / 100:.2f}", "level": required_level(bp),
                               "reference": fmt(ref, data.currency), "partner": fmt(price, data.currency)})
    conn.execute("UPDATE quotes SET total_minor=? WHERE id=?", (total, quote_id))


def create_quote(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, data: QuoteIn) -> int:
    actor.require(Perm.QUOTES_CREATE)
    get_company(conn, actor, data.company_id)
    with transaction(conn):
        now = utcnow()
        qid = conn.execute(
            "INSERT INTO quotes (company_id, contact_id, opportunity_id, language_code, currency,"
            " valid_until, notes, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (data.company_id, data.contact_id, data.opportunity_id, data.language_code, data.currency,
             data.valid_until.isoformat(), data.notes, actor.id, now, now)).lastrowid
        _write_lines(conn, settings, actor, qid, data)
        audit.log(conn, "quote.created", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="quote", entity_id=qid, details={"company_id": data.company_id})
    return qid


def update_quote(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, quote_id: int,
                 data: QuoteIn) -> None:
    """Replace the quote's content. Withdraws its approval; old discount
    requests are invalidated and new ones are raised for the new lines."""
    actor.require(Perm.QUOTES_CREATE)
    with transaction(conn):
        q = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
        if not q:
            raise PricingError("No such quote.")
        if q["status"] in ("sent", "accepted", "declined", "expired"):
            raise PricingError(f"A {q['status']} quote cannot be edited. Create a new one.")
        conn.execute("UPDATE discount_requests SET status='invalidated', decision_comment="
                     "'quote edited' WHERE quote_id=? AND status IN ('pending','approved')", (quote_id,))
        # Lines without a discount history are deleted; lines a discount request points
        # to are kept for the record but retired (sort_order -1, no longer in the total).
        conn.execute("DELETE FROM quote_lines WHERE quote_id=? AND sort_order>=0 AND id NOT IN"
                     " (SELECT quote_line_id FROM discount_requests)", (quote_id,))
        conn.execute("UPDATE quote_lines SET sort_order=-1, line_total_minor=0 WHERE quote_id=?"
                     " AND sort_order>=0", (quote_id,))
        conn.execute("UPDATE quotes SET contact_id=?, language_code=?, currency=?, valid_until=?, notes=?,"
                     " version=version+1, status='draft', approved_hash=NULL, approved_by=NULL,"
                     " approved_at=NULL, updated_at=? WHERE id=?",
                     (data.contact_id, data.language_code, data.currency, data.valid_until.isoformat(),
                      data.notes, utcnow(), quote_id))
        _write_lines(conn, settings, actor, quote_id, data)
        if q["status"] in ("submitted", "approved"):
            conn.execute("INSERT INTO approval_events (entity_type, entity_id, entity_version, action,"
                         " actor_user_id, comment, occurred_at) VALUES ('quote',?,?,?,?,?,?)",
                         (quote_id, q["version"] + 1, "invalidated", actor.id, "edited", utcnow()))
        audit.log(conn, "quote.edited", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="quote", entity_id=quote_id,
                  details={"approval_withdrawn": q["status"] in ("submitted", "approved")})


def active_lines(conn: sqlite3.Connection, quote_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT ql.*, p.title AS product FROM quote_lines ql LEFT JOIN products p"
                        " ON p.id=ql.product_id WHERE ql.quote_id=? AND ql.sort_order>=0"
                        " ORDER BY ql.sort_order", (quote_id,)).fetchall()


def decide_discount(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, request_id: int,
                    *, approve: bool, comment: str = "") -> None:
    with transaction(conn):
        r = conn.execute("SELECT * FROM discount_requests WHERE id=?", (request_id,)).fetchone()
        if not r:
            raise PricingError("No such discount request.")
        if r["status"] != "pending":
            raise PricingError(f"This request is already {r['status']}.")
        if r["requested_by"] == actor.id:
            raise PermissionDenied("Nobody can approve their own discount request.")
        perm = Perm.DISCOUNT_APPROVE_STANDARD if r["required_level"] == "standard" \
            else Perm.DISCOUNT_APPROVE_HIGH
        if not actor.can(perm):
            who = "the Operational Manager" if r["required_level"] == "standard" else "the VP"
            raise PermissionDenied(f"A {r['discount_bp'] / 100:.2f}% discount must be decided by {who}.")
        if not approve and len(comment.strip()) < 3:
            raise PricingError("Please give a reason for rejecting.")
        now = utcnow()
        conn.execute("UPDATE discount_requests SET status=?, approver_id=?, approved_at=?,"
                     " decision_comment=? WHERE id=?",
                     ("approved" if approve else "rejected", actor.id, now, comment, request_id))
        conn.execute("INSERT INTO approval_events (entity_type, entity_id, action, actor_user_id, comment,"
                     " occurred_at) VALUES ('discount',?,?,?,?,?)",
                     (request_id, "approved" if approve else "rejected", actor.id, comment, now))
        audit.log(conn, "discount.approved" if approve else "discount.rejected", actor_user_id=actor.id,
                  environment=settings.app_env, entity_type="discount", entity_id=request_id,
                  details={"quote_id": r["quote_id"], "discount_pct": f"{r['discount_bp'] / 100:.2f}",
                           "level": r["required_level"], "comment": comment})


def _pending_discounts(conn, quote_id: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM discount_requests WHERE quote_id=? AND status='pending'",
                        (quote_id,)).fetchone()[0]


def submit_quote(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, quote_id: int) -> None:
    actor.require(Perm.QUOTES_CREATE)
    with transaction(conn):
        q = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
        if q["status"] not in ("draft", "changes_requested"):
            raise PricingError(f"A {q['status']} quote cannot be submitted.")
        if q["valid_until"] < date.today().isoformat():
            raise PricingError("The quote validity has passed.")
        if _pending_discounts(conn, quote_id):
            raise PricingError("Discount requests are still pending approval.")
        if conn.execute("SELECT COUNT(*) FROM discount_requests WHERE quote_id=? AND status='rejected'"
                        " AND quote_line_id IN (SELECT id FROM quote_lines WHERE quote_id=? AND sort_order>=0)",
                        (quote_id, quote_id)).fetchone()[0]:
            raise PricingError("A discount was rejected. Change the price before submitting.")
        conn.execute("UPDATE quotes SET status='submitted', updated_at=? WHERE id=?", (utcnow(), quote_id))
        conn.execute("INSERT INTO approval_events (entity_type, entity_id, entity_version, content_hash,"
                     " action, actor_user_id, occurred_at) VALUES ('quote',?,?,?,'submitted',?,?)",
                     (quote_id, q["version"], _quote_hash(conn, quote_id), actor.id, utcnow()))
        audit.log(conn, "quote.submitted", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="quote", entity_id=quote_id)


def approve_quote(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, quote_id: int,
                  *, approve: bool = True, comment: str = "") -> None:
    with transaction(conn):
        q = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
        refusal = quote_approval_refusal(actor, q, _pending_discounts(conn, quote_id))
        if refusal:
            raise PermissionDenied(refusal)
        now = utcnow()
        h = _quote_hash(conn, quote_id)
        if approve:
            conn.execute("UPDATE quotes SET status='approved', approved_hash=?, approved_by=?, approved_at=?,"
                         " updated_at=? WHERE id=?", (h, actor.id, now, now, quote_id))
        else:
            conn.execute("UPDATE quotes SET status='changes_requested', updated_at=? WHERE id=?", (now, quote_id))
        conn.execute("INSERT INTO approval_events (entity_type, entity_id, entity_version, content_hash,"
                     " action, actor_user_id, comment, occurred_at) VALUES ('quote',?,?,?,?,?,?,?)",
                     (quote_id, q["version"], h, "approved" if approve else "changes_requested",
                      actor.id, comment, now))
        audit.log(conn, "quote.approved" if approve else "quote.changes_requested",
                  actor_user_id=actor.id, environment=settings.app_env, entity_type="quote",
                  entity_id=quote_id, details={"comment": comment})


def quote_is_issuable(conn: sqlite3.Connection, quote_id: int) -> str | None:
    q = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
    if q["status"] not in ("approved", "sent"):
        return "The quotation is not approved."
    if q["approved_hash"] != _quote_hash(conn, quote_id):
        return "The quotation changed after approval."
    if q["valid_until"] < date.today().isoformat():
        return "The quotation has expired."
    return None


_LABELS = {
    "en": ("Quotation", "Valid until", "Description", "Qty", "Unit price", "Total", "Prices in"),
    "es": ("Cotización", "Válida hasta", "Descripción", "Cant.", "Precio unitario", "Total", "Precios en"),
    "it": ("Preventivo", "Valido fino al", "Descrizione", "Q.tà", "Prezzo unitario", "Totale", "Prezzi in"),
    "ar": ("عرض سعر", "صالح حتى", "الوصف", "الكمية", "سعر الوحدة", "الإجمالي", "الأسعار بعملة"),
    "pt": ("Cotação", "Válida até", "Descrição", "Qtd.", "Preço unitário", "Total", "Preços em"),
}


def render_quote_text(conn: sqlite3.Connection, quote_id: int, language: str | None = None) -> str:
    """The quotation as text in the partner's language (or `language`), for the approved quote email."""
    q = conn.execute("SELECT q.*, c.name AS company FROM quotes q JOIN companies c ON c.id=q.company_id"
                     " WHERE q.id=?", (quote_id,)).fetchone()
    t, valid, desc, qty, unit, total, cur = _LABELS.get(language or q["language_code"], _LABELS["en"])
    lines = [f"{t} OA-Q{q['id']:05d} · {q['company']}", f"{valid}: {q['valid_until']}", ""]
    for ln in active_lines(conn, quote_id):
        lines.append(f"- {ln['description']} · {qty} {ln['quantity']} · {unit} {fmt(ln['unit_price_minor'])}"
                     f" · {total} {fmt(ln['line_total_minor'])}")
    lines += ["", f"{total}: {fmt(q['total_minor'], q['currency'])}", f"{cur} {q['currency']}"]
    if q["notes"]:
        lines += ["", q["notes"]]
    return "\n".join(lines)


_INTRO = {
    "en": "Dear partner,\n\nAs agreed, please find our quotation below.",
    "es": "Estimado socio:\n\nTal como acordamos, le enviamos nuestra cotización.",
    "it": "Gentile partner,\n\ncome concordato, Le inviamo il nostro preventivo.",
    "ar": "شريكنا العزيز،\n\nكما اتفقنا، نرسل إليكم عرض السعر أدناه.",
    "pt": "Prezado parceiro,\n\nconforme combinado, enviamos abaixo nossa cotação.",
}


def create_quote_message(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                         quote_id: int, *, channel: str = "email", intro: str | None = None) -> int:
    """Draft the message that carries an approved quotation. It is commercial,
    so only the System Owner (or VP) can approve it; sending marks the quote sent."""
    from . import messages
    refusal = quote_is_issuable(conn, quote_id)
    if refusal:
        raise PricingError(refusal)
    q = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
    language = q["language_code"]
    body = f"{intro or _INTRO.get(language, _INTRO['en'])}\n\n{render_quote_text(conn, quote_id)}"
    second = lang.translation_language(language) if channel == "email" else None
    if second:   # Brazil: the same quotation again in English under the Portuguese one
        body = lang.with_translation(body, f"{_INTRO[second]}\n\n{render_quote_text(conn, quote_id, second)}",
                                     language)
    subjects = {"en": "Quotation", "es": "Cotización", "it": "Preventivo", "ar": "عرض سعر", "pt": "Cotação"}
    return messages.create(
        conn, settings, actor, company_id=q["company_id"], contact_id=q["contact_id"], channel=channel,
        kind="quote", language=language,
        subject=f"{subjects.get(language, 'Quotation')} OA-Q{quote_id:05d} · OceanAir Travels",
        body=body, quote_id=quote_id)


def set_quote_outcome(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, quote_id: int,
                      outcome: str) -> None:
    actor.require(Perm.QUOTES_CREATE)
    if outcome not in ("accepted", "declined", "expired"):
        raise PricingError("Outcome must be accepted, declined or expired.")
    with transaction(conn):
        q = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
        if q["status"] != "sent":
            raise PricingError("Only a sent quotation can be accepted or declined.")
        conn.execute("UPDATE quotes SET status=?, updated_at=? WHERE id=?", (outcome, utcnow(), quote_id))
        log_interaction(conn, settings, actor, company_id=q["company_id"], channel="note",
                        direction="internal", body=f"Quotation OA-Q{quote_id:05d} {outcome}.",
                        in_transaction=True)
        audit.log(conn, f"quote.{outcome}", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="quote", entity_id=quote_id)
