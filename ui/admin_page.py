"""Dashboard, reports, creative assets and settings."""
from __future__ import annotations

import json

import streamlit as st

from app import assets as assets_mod, leads, messages, reports
from app.config import PROJECT_ROOT
from app.rbac import Perm
from ui.common import LANG_NAMES, MARKETS, flash, run_action, table, users


def dashboard(conn, settings, user) -> None:
    st.title("Dashboard")
    flash()
    queue = [q for q in messages.approval_queue(conn, user) if q["can_approve"]]
    pending_disc = conn.execute("SELECT COUNT(*) FROM discount_requests WHERE status='pending'").fetchone()[0]
    due = conn.execute("SELECT COUNT(*) FROM follow_ups WHERE status='scheduled' AND due_at<=strftime("
                       "'%Y-%m-%dT%H:%M:%SZ','now')").fetchone()[0]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Waiting for your approval", len(queue))
    c2.metric("Discount requests pending", pending_disc)
    c3.metric("Follow-ups due", due)
    c4.metric("Approved products", conn.execute("SELECT COUNT(*) FROM products WHERE status='approved'").fetchone()[0])
    if not user.can(Perm.REPORTS_VIEW):
        return
    tabs = st.tabs(["Consolidated", *MARKETS.values()])
    for tab, market in zip(tabs, [None, *MARKETS]):
        with tab:
            pipe = {r["status"]: r["companies"] for r in reports.pipeline(conn, user, market)}
            cols = st.columns(6)
            for col, s in zip(cols, ["new", "qualified", "contacted", "replied", "negotiating", "partner"]):
                col.metric(s.title(), pipe.get(s, 0))
            st.write("**Funnel by language**" if market else "**Funnel by market**")
            table(reports.funnel(conn, user, "language" if market else "market", market), "No data yet.")
            st.write("**Revenue (confirmed bookings)**")
            table(reports.revenue(conn, user, "assigned_user", market), "No confirmed bookings yet.")


def reports_page(conn, settings, user) -> None:
    st.header("Sales analytics")
    c1, c2 = st.columns(2)
    by = c1.selectbox("Group by", list(reports.DIMENSIONS))
    market = c2.selectbox("Market", [None, *MARKETS], format_func=lambda m: MARKETS.get(m, "All markets"))
    st.write("**Funnel** (rates show their counts: small numbers mislead)")
    table(reports.funnel(conn, user, by, market))
    st.write("**By outreach channel**")
    table(reports.by_channel(conn, user, market), "Nothing sent yet.")
    st.write("**Revenue and bookings**")
    table(reports.revenue(conn, user, by, market), "No confirmed bookings yet.")
    st.write("**Opportunities**")
    table(reports.opportunities_summary(conn, user, market), "No opportunities yet.")
    st.write("**AI usage**")
    table(conn.execute("SELECT purpose, status, COUNT(*) AS calls, SUM(input_tokens) AS input_tokens,"
                       " SUM(output_tokens) AS output_tokens FROM llm_calls GROUP BY purpose, status").fetchall())


def assets_page(conn, settings, user) -> None:
    st.header("Creative assets")
    flash()
    st.caption("Email banners made in PhotoCraft from Ocean Air's own photos. Only approved banners can be "
               "attached to messages. Editable sources: assets/design/*.pcraft")
    rows = assets_mod.list_assets(conn)
    if not rows and user.can(Perm.CATALOGUE_EDIT) and st.button("Register the banners from assets/email/manifest.json"):
        run_action(lambda: assets_mod.register_from_manifest(conn, settings, user), "Registered as drafts.")
    for a in rows:
        st.subheader(f"{a['title']}  ·  {a['status']}")
        st.image(str(PROJECT_ROOT / a["file_path"]), width=600)
        st.caption(f"Language: {LANG_NAMES.get(a['language_code'], 'any')} · regions: "
                   f"{', '.join(json.loads(a['destinations_json']))} · alt: {a['alt_text']}")
        if a["notes"]:
            st.warning(a["notes"])
        c1, c2 = st.columns(2)
        if a["status"] != "approved" and user.can(Perm.ASSETS_APPROVE) and c1.button("Approve", key=f"aa{a['id']}"):
            run_action(lambda: assets_mod.set_status(conn, settings, user, a["id"], "approved"), "Approved.")
        if a["status"] != "archived" and user.can(Perm.CATALOGUE_EDIT) and c2.button("Archive", key=f"ar{a['id']}"):
            run_action(lambda: assets_mod.set_status(conn, settings, user, a["id"], "archived"), "Archived.")


def settings_page(conn, settings, user) -> None:
    st.header("Settings")
    flash()
    t_lang, t_terms, t_supp, t_stop = st.tabs(["Language owners", "Approved terminology", "Do-not-contact list",
                                               "Stop all outreach"])
    with t_lang:
        st.caption("Who gets new leads by default, by the prospect's preferred language. Empty = shared pool "
                   "(the seller with the fewest open leads). Each seller's emails go out from their own Gmail. "
                   "A sales manager can approve first-contact emails only in the languages listed here for them.")
        people = users(conn)
        rows = conn.execute("SELECT * FROM language_owners").fetchall()
        move = st.checkbox("When saving, also move that language's companies nobody has written to yet, and their "
                           "drafts not yet submitted, to the new owner", value=True,
                           disabled=not user.can(Perm.SETTINGS_MANAGE))
        for r in rows:
            c1, c2, c3 = st.columns([1, 2, 1])
            c1.write(LANG_NAMES.get(r["language_code"], r["language_code"]))
            opts = [None, *people]
            pick = c2.selectbox("Owner", opts, index=opts.index(r["user_id"]) if r["user_id"] in opts else 0,
                                format_func=lambda u: people.get(u, "Shared pool"), key=f"lo{r['language_code']}")
            if user.can(Perm.SETTINGS_MANAGE) and c3.button("Save", key=f"los{r['language_code']}"):
                moved = run_action(lambda: leads.set_language_owner(conn, settings, user, r["language_code"], pick,
                                                                    move_open_work=move), rerun=False)
                if moved is not None:
                    st.session_state["flash"] = (f"Saved. Moved {moved['companies']} companies and "
                                                 f"{moved['drafts']} drafts." if move else "Saved.")
                    st.rerun()
    with t_terms:
        table(conn.execute("SELECT language_code, term_en, approved_term, note FROM terminology ORDER BY"
                           " language_code, term_en").fetchall())
        if user.can(Perm.SETTINGS_MANAGE):
            with st.form("term"):
                c1, c2, c3 = st.columns(3)
                lang = c1.selectbox("Language", list(LANG_NAMES), format_func=LANG_NAMES.get)
                en, tr = c2.text_input("English term"), c3.text_input("Approved term")
                if st.form_submit_button("Save term"):
                    run_action(lambda: leads.save_terminology(conn, settings, user, lang, en, tr), "Saved.")
    with t_supp:
        table(conn.execute("SELECT kind, value, reason, created_at FROM suppression ORDER BY created_at DESC").fetchall(),
              "Nobody has opted out yet.")
        if user.can(Perm.SUPPRESSION_MANAGE):
            with st.form("supp"):
                c1, c2 = st.columns(2)
                kind = c1.selectbox("Kind", ["email", "domain", "phone"])
                value = c2.text_input("Value")
                if st.form_submit_button("Add to do-not-contact list"):
                    run_action(lambda: leads.suppress(conn, settings, user, kind=kind, value=value, reason="manual"),
                               "Added.")
    with t_stop:
        from ui.today_page import stop_switch
        stop_switch(conn, settings, user)
