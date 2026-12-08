"""Quotations, discount approvals, opportunities and bookings."""
from __future__ import annotations

from datetime import date, timedelta

import streamlit as st

from app import deals, pricing
from app.rbac import Perm
from ui import theme
from ui.common import LANG_NAMES, flash, run_action, table


def render(conn, settings, user) -> None:
    theme.page_header("Deals, quotations and bookings", "Quotations, discount approvals, opportunities and "
                      "bookings. Nothing commercial reaches a partner without the required approval.",
                      page="Deals and quotations")
    flash()
    pending = conn.execute("SELECT COUNT(*) FROM discount_requests WHERE status='pending'").fetchone()[0]
    t_q, t_d, t_o, t_b = st.tabs(["Quotations", f"Discount approvals ({pending})", "Opportunities", "Bookings"])
    companies = {r["id"]: r["name"] for r in conn.execute(
        "SELECT id, name FROM companies WHERE status NOT IN ('do_not_contact','not_fit') ORDER BY name")}
    with t_q:
        quotes(conn, settings, user, companies)
    with t_d:
        discounts(conn, settings, user)
    with t_o:
        opportunities(conn, settings, user, companies)
    with t_b:
        bookings(conn, settings, user, companies)


def quotes(conn, settings, user, companies) -> None:
    st.info("Discounts are calculated from the internal reference price (never the public price). "
            "Up to 15%: Operational Manager. Above 15%: VP. Nobody approves their own request. "
            "Quotations are issued only after the System Owner approves them.", icon=":material/gavel:")
    if user.can(Perm.QUOTES_CREATE) and companies:
        with st.expander("New quotation"):
            products = {r["id"]: f"{r['title']} ({r['destination']})" for r in conn.execute(
                "SELECT p.id, p.title, d.name AS destination FROM products p JOIN destinations d ON"
                " d.id=p.destination_id WHERE p.status='approved' ORDER BY p.title")}
            with st.form("newquote"):
                c1, c2, c3 = st.columns(3)
                cid = c1.selectbox("Company", list(companies), format_func=companies.get)
                currency = c2.selectbox("Currency", ["AED", "EUR", "USD"])
                lang = c3.selectbox("Language", list(LANG_NAMES), format_func=LANG_NAMES.get)
                valid = st.date_input("Valid until", date.today() + timedelta(days=30))
                lines = []
                for i in range(3):
                    st.markdown(f"**Line {i + 1}**")
                    a, b, c, d = st.columns([3, 1, 1, 2])
                    pid = a.selectbox("Product", [None, *products], format_func=lambda x: products.get(x, "—"), key=f"qp{i}")
                    qty = b.number_input("Qty", 1, 10000, 10, key=f"qq{i}")
                    price = c.text_input("Unit price", key=f"qu{i}")
                    reason = d.text_input("Discount reason (if below reference)", key=f"qr{i}")
                    if pid and price:
                        lines.append(pricing.QuoteLineIn(product_id=pid, description=products[pid], quantity=qty,
                                                         unit_price=price, discount_reason=reason))
                notes = st.text_area("Notes shown on the quotation")
                if st.form_submit_button("Create quotation", type="primary", icon=":material/request_quote:"):
                    run_action(lambda: pricing.create_quote(conn, settings, user, pricing.QuoteIn(
                        company_id=cid, language_code=lang, currency=currency, valid_until=valid, notes=notes,
                        contact_id=(conn.execute("SELECT id FROM contacts WHERE company_id=? AND email IS NOT NULL"
                                                 " LIMIT 1", (cid,)).fetchone() or [None])[0],
                        lines=lines)), "Quotation created. Discounts, if any, were sent for approval.")
    rows = conn.execute("SELECT q.id, c.name AS company, q.status, q.currency, printf('%.2f', q.total_minor/100.0)"
                        " AS total, q.valid_until, q.version FROM quotes q JOIN companies c ON c.id=q.company_id"
                        " ORDER BY q.id DESC").fetchall()
    table(rows, "No quotations yet.")
    if not rows:
        return
    st.divider()
    qid = st.selectbox("Open quotation", [r["id"] for r in rows], format_func=lambda i: f"OA-Q{i:05d}")
    with st.container(border=True):
        st.text(pricing.render_quote_text(conn, qid))
    theme.section("Discounts on this quotation")
    table(conn.execute("SELECT id, status, printf('%.2f%%', discount_bp/100.0) AS discount, required_level,"
                       " reason, approved_at FROM discount_requests WHERE quote_id=?", (qid,)).fetchall(),
          "No discounts on this quotation.")
    q = conn.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()
    row = st.container(horizontal=True, vertical_alignment="bottom")
    if q["status"] in ("draft", "changes_requested") and row.button("Submit for approval", type="primary",
                                                                   icon=":material/send:"):
        run_action(lambda: pricing.submit_quote(conn, settings, user, qid), "Submitted.")
    if q["status"] == "submitted" and user.can(Perm.QUOTES_APPROVE):
        if row.button("Approve quotation", type="primary", icon=":material/check:"):
            run_action(lambda: pricing.approve_quote(conn, settings, user, qid), "Quotation approved.")
        if row.button("Request changes", icon=":material/undo:"):
            run_action(lambda: pricing.approve_quote(conn, settings, user, qid, approve=False), "Sent back.")
    if q["status"] == "approved" and row.button("Draft the quotation email", type="primary", icon=":material/mail:"):
        run_action(lambda: pricing.create_quote_message(conn, settings, user, qid),
                   "Email drafted. Submit it under Outreach; the System Owner approves it.")
    if q["status"] == "sent":
        outcome = row.selectbox("Outcome", ["accepted", "declined", "expired"])
        if row.button("Record outcome", type="primary", icon=":material/save:"):
            run_action(lambda: pricing.set_quote_outcome(conn, settings, user, qid, outcome), "Recorded.")


def discounts(conn, settings, user) -> None:
    rows = conn.execute(
        "SELECT r.id, c.name AS company, p.title AS product, r.currency,"
        " printf('%.2f', r.reference_price_minor/100.0) AS reference, printf('%.2f', r.partner_price_minor/100.0)"
        " AS partner_price, printf('%.2f%%', r.discount_bp/100.0) AS discount, r.required_level, r.reason,"
        " u.full_name AS requested_by, r.requested_by AS requester_id, r.status, r.valid_until"
        " FROM discount_requests r JOIN companies c ON c.id=r.company_id LEFT JOIN products p ON p.id=r.product_id"
        " LEFT JOIN users u ON u.id=r.requested_by ORDER BY r.status='pending' DESC, r.id DESC").fetchall()
    table([{k: r[k] for k in r.keys() if k != "requester_id"} for r in rows], "No discount requests.")
    for r in [r for r in rows if r["status"] == "pending"]:
        perm = Perm.DISCOUNT_APPROVE_STANDARD if r["required_level"] == "standard" else Perm.DISCOUNT_APPROVE_HIGH
        if not user.can(perm) or r["requester_id"] == user.id:
            continue
        with st.expander(f"Decide #{r['id']}: {r['company']} · {r['discount']} ({r['required_level']})"):
            comment = st.text_input("Comment", key=f"dc{r['id']}")
            row = st.container(horizontal=True)
            if row.button("Approve", key=f"da{r['id']}", type="primary", icon=":material/check:"):
                run_action(lambda: pricing.decide_discount(conn, settings, user, r["id"], approve=True,
                                                           comment=comment), "Discount approved.")
            if row.button("Reject", key=f"{theme.DANGER}dr{r['id']}", icon=":material/close:"):
                run_action(lambda: pricing.decide_discount(conn, settings, user, r["id"], approve=False,
                                                           comment=comment), "Discount rejected.")


def opportunities(conn, settings, user, companies) -> None:
    if user.can(Perm.LEADS_EDIT) and companies:
        with st.form("newopp"):
            c1, c2 = st.columns(2)
            cid = c1.selectbox("Company", list(companies), format_func=companies.get, key="oc")
            title = c2.text_input("Deal", "Egypt group series 2027")
            c3, c4, c5 = st.columns(3)
            value = c3.number_input("Estimated value", 0.0, 1e9, 0.0)
            cur = c4.selectbox("Currency", ["AED", "EUR", "USD"], key="ocur")
            volume = c5.text_input("Expected volume", "10 groups a year")
            if st.form_submit_button("Add opportunity", type="primary", icon=":material/add_chart:"):
                run_action(lambda: deals.create_opportunity(conn, settings, user, deals.OpportunityIn(
                    company_id=cid, title=title, estimated_value=value or None, currency=cur,
                    expected_volume=volume)), "Opportunity added.")
    rows = conn.execute("SELECT o.id, c.name AS company, o.title, o.stage, o.currency,"
                        " printf('%.2f', coalesce(o.estimated_value_minor,0)/100.0) AS value, o.expected_volume,"
                        " u.full_name AS owner FROM opportunities o JOIN companies c ON c.id=o.company_id"
                        " LEFT JOIN users u ON u.id=o.owner_user_id ORDER BY o.updated_at DESC").fetchall()
    table(rows, "No opportunities yet.")
    if rows and user.can(Perm.LEADS_EDIT):
        theme.section("Move an opportunity")
        c1, c2, c3, c4 = st.columns(4, vertical_alignment="bottom")
        oid = c1.selectbox("Opportunity", [r["id"] for r in rows])
        stage = c2.selectbox("Move to", deals.STAGES)
        reason = c3.text_input("Lost reason (if lost)")
        if c4.button("Update stage", icon=":material/trending_flat:"):
            run_action(lambda: deals.set_stage(conn, settings, user, oid, stage, reason or None), "Updated.")


def bookings(conn, settings, user, companies) -> None:
    if user.can(Perm.BOOKINGS_EDIT) and companies:
        with st.form("newbooking"):
            c1, c2, c3 = st.columns(3)
            cid = c1.selectbox("Company", list(companies), format_func=companies.get, key="bc")
            amount = c2.number_input("Amount", 0.0, 1e9, 0.0)
            cur = c3.selectbox("Currency", ["AED", "EUR", "USD"], key="bcur")
            c4, c5, c6 = st.columns(3)
            pax = c4.number_input("Guests", 1, 10000, 2)
            travel = c5.date_input("Travel date", date.today() + timedelta(days=60))
            status = c6.selectbox("Status", ["requested", "confirmed", "cancelled"])
            ref = st.text_input("Booking reference")
            if st.form_submit_button("Record booking", type="primary", icon=":material/event_available:"):
                run_action(lambda: deals.record_booking(conn, settings, user, deals.BookingIn(
                    company_id=cid, amount=amount, currency=cur, pax=pax, travel_date=travel, status=status,
                    reference=ref or None)), "Booking recorded.")
    table(conn.execute("SELECT b.id, c.name AS company, b.travel_date, b.pax, b.currency,"
                       " printf('%.2f', b.amount_minor/100.0) AS amount, b.status, b.reference FROM bookings b"
                       " JOIN companies c ON c.id=b.company_id ORDER BY b.id DESC").fetchall(), "No bookings yet.")
    st.caption("Confirmations to partners are messages of kind 'booking confirmation' and need owner approval.")
