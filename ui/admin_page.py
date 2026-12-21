"""Dashboard, reports, creative assets and settings."""
from __future__ import annotations

import html
import json

import streamlit as st

from app import assets as assets_mod, leads, live_prep, messages, reports
from app.config import PROJECT_ROOT
from app.rbac import Perm
from ui import theme
from ui.common import LANG_NAMES, MARKETS, flash, mail_provider, run_action, table, users


def dashboard(conn, settings, user) -> None:
    theme.page_header("Dashboard", "Your queue at a glance, then the pipeline for all markets and for each one.")
    flash()
    queue = [q for q in messages.approval_queue(conn, user) if q["can_approve"]]
    pending_disc = conn.execute("SELECT COUNT(*) FROM discount_requests WHERE status='pending'").fetchone()[0]
    due = conn.execute("SELECT COUNT(*) FROM follow_ups WHERE status='scheduled' AND due_at<=strftime("
                       "'%Y-%m-%dT%H:%M:%SZ','now')").fetchone()[0]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Waiting for your approval", len(queue), icon=":material/approval:")
    c2.metric("Discount requests pending", pending_disc, icon=":material/percent:")
    c3.metric("Follow-ups due", due, icon=":material/schedule:")
    c4.metric("Approved products", conn.execute("SELECT COUNT(*) FROM products WHERE status='approved'").fetchone()[0],
              icon=":material/verified:")
    if not user.can(Perm.REPORTS_VIEW):
        return
    theme.section("Pipeline", "companies by status")
    tabs = st.tabs(["Consolidated", *MARKETS.values()])
    for tab, market in zip(tabs, [None, *MARKETS]):
        with tab:
            pipe = {r["status"]: r["companies"] for r in reports.pipeline(conn, user, market)}
            cols = st.columns(6)
            for col, s in zip(cols, ["new", "qualified", "contacted", "replied", "negotiating", "partner"]):
                col.metric(s.title(), pipe.get(s, 0))
            theme.section("Funnel by language" if market else "Funnel by market")
            table(reports.funnel(conn, user, "language" if market else "market", market), "No data yet.")
            theme.section("Revenue", "confirmed bookings")
            table(reports.revenue(conn, user, "assigned_user", market), "No confirmed bookings yet.")


def reports_page(conn, settings, user) -> None:
    theme.page_header("Sales analytics", "Funnel, channels, revenue and AI usage, grouped the way you choose.")
    c1, c2 = st.columns(2)
    by = c1.selectbox("Group by", list(reports.DIMENSIONS))
    market = c2.selectbox("Market", [None, *MARKETS], format_func=lambda m: MARKETS.get(m, "All markets"))
    theme.section("Funnel", "rates show their counts: small numbers mislead")
    table(reports.funnel(conn, user, by, market))
    theme.section("By outreach channel")
    table(reports.by_channel(conn, user, market), "Nothing sent yet.")
    theme.section("Revenue and bookings")
    table(reports.revenue(conn, user, by, market), "No confirmed bookings yet.")
    theme.section("Opportunities")
    table(reports.opportunities_summary(conn, user, market), "No opportunities yet.")
    theme.section("AI usage")
    table(conn.execute("SELECT purpose, status, COUNT(*) AS calls, SUM(input_tokens) AS input_tokens,"
                       " SUM(output_tokens) AS output_tokens FROM llm_calls GROUP BY purpose, status").fetchall())


def assets_page(conn, settings, user) -> None:
    theme.page_header("Creative assets", "Email banners made in PhotoCraft from Ocean Air's own photos. Only "
                      "approved banners can be attached to messages; each email shows them with the partner's "
                      "name in the top-right corner. Editable sources: assets/design/*.pcraft")
    flash()
    rows = assets_mod.list_assets(conn)
    label = ("Load new and changed banners from assets/email/manifest.json" if rows
             else "Register the banners from assets/email/manifest.json")
    if user.can(Perm.CATALOGUE_EDIT) and st.button(label, type="primary" if not rows else "secondary",
                                                   icon=":material/add_photo_alternate:"):
        run_action(lambda: assets_mod.register_from_manifest(conn, settings, user),
                   "Loaded. New and changed banners are drafts until approved.")
    waiting = sum(a["status"] == "draft" for a in rows)
    if waiting:
        st.info(f"{waiting} banner(s) waiting for approval. An email whose banner is not approved cannot be "
                "placed in Gmail or sent.")
    tones = {"approved": "ok", "draft": "warn", "archived": ""}
    for a in rows:
        with st.container(border=True):
            st.html(f'<div class="oa-card-title">{html.escape(a["title"])}'
                    f'{theme.chip(a["status"], tones.get(a["status"], ""))}</div>')
            st.image(str(PROJECT_ROOT / a["file_path"]), width=600)
            st.caption(f"Language: {LANG_NAMES.get(a['language_code'], 'any')} · regions: "
                       f"{', '.join(json.loads(a['destinations_json']))} · alt: {a['alt_text']}")
            if a["notes"]:
                st.warning(a["notes"])
            row = st.container(horizontal=True)
            if a["status"] != "approved" and user.can(Perm.ASSETS_APPROVE) and row.button(
                    "Approve", key=f"aa{a['id']}", type="primary", icon=":material/check:"):
                run_action(lambda: assets_mod.set_status(conn, settings, user, a["id"], "approved"), "Approved.")
            if a["status"] != "archived" and user.can(Perm.CATALOGUE_EDIT) and row.button(
                    "Archive", key=f"{theme.DANGER}ar{a['id']}", icon=":material/archive:"):
                run_action(lambda: assets_mod.set_status(conn, settings, user, a["id"], "archived"), "Archived.")


def settings_page(conn, settings, user) -> None:
    theme.page_header("Settings", "Who owns each language, the sending mailboxes, approved terminology, the "
                      "do-not-contact list and the stop switch.")
    flash()
    t_lang, t_live, t_terms, t_supp, t_stop = st.tabs(["Language owners", "Sending", "Approved terminology",
                                                       "Do-not-contact list", "Stop all outreach"])
    with t_live:
        sending_panel(conn, settings, user)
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
            c1, c2, c3 = st.columns([1, 2, 1], vertical_alignment="bottom")
            c1.markdown(f"**{LANG_NAMES.get(r['language_code'], r['language_code'])}**")
            opts = [None, *people]
            pick = c2.selectbox("Owner", opts, index=opts.index(r["user_id"]) if r["user_id"] in opts else 0,
                                format_func=lambda u: people.get(u, "Shared pool"), key=f"lo{r['language_code']}")
            if user.can(Perm.SETTINGS_MANAGE) and c3.button("Save", key=f"los{r['language_code']}",
                                                            icon=":material/save:"):
                moved = run_action(lambda: leads.set_language_owner(conn, settings, user, r["language_code"], pick,
                                                                    move_open_work=move), rerun=False)
                if moved is not None:
                    st.session_state["flash"] = (f"Saved. Moved {moved['companies']} companies and "
                                                 f"{moved['drafts']} drafts." if move else "Saved.")
                    st.rerun()
            if r["user_id"] is not None:
                # Approved emails in this language go to this person's Gmail Drafts.
                problem = messages.mailbox_problem(conn, r["user_id"])
                if problem:
                    st.warning(f"Approved {LANG_NAMES.get(r['language_code'], r['language_code'])} emails "
                               f"cannot reach a Gmail mailbox yet: {problem}", icon=":material/warning:")
    with t_terms:
        table(conn.execute("SELECT language_code, term_en, approved_term, note FROM terminology ORDER BY"
                           " language_code, term_en").fetchall())
        if user.can(Perm.SETTINGS_MANAGE):
            with st.form("term"):
                c1, c2, c3 = st.columns(3)
                lang = c1.selectbox("Language", list(LANG_NAMES), format_func=LANG_NAMES.get)
                en, tr = c2.text_input("English term"), c3.text_input("Approved term")
                if st.form_submit_button("Save term", type="primary", icon=":material/save:"):
                    run_action(lambda: leads.save_terminology(conn, settings, user, lang, en, tr), "Saved.")
    with t_supp:
        table(conn.execute("SELECT kind, value, reason, created_at FROM suppression ORDER BY created_at DESC").fetchall(),
              "Nobody has opted out yet.")
        if user.can(Perm.SUPPRESSION_MANAGE):
            with st.form("supp"):
                c1, c2 = st.columns(2)
                kind = c1.selectbox("Kind", ["email", "domain", "phone"])
                value = c2.text_input("Value")
                if st.form_submit_button("Add to do-not-contact list", type="primary", icon=":material/block:"):
                    run_action(lambda: leads.suppress(conn, settings, user, kind=kind, value=value, reason="manual"),
                               "Added.")
    with t_stop:
        from ui.today_page import stop_switch
        stop_switch(conn, settings, user)


def sending_panel(conn, settings, user) -> None:
    """The sending mailboxes, today's counts against the daily limit, and the go-live clean-up."""
    st.caption("“Approve → Gmail Drafts” puts the email in the seller's Gmail Drafts; it is sent from Gmail. "
               "“Approve and send” (System Owner) sends it at once from the seller's mailbox, after a confirm box "
               "showing the recipient. The stop switch still wins. Every send is in the audit log.")
    if settings.outbound_mode == "test":
        st.warning(f"Test mode is on (OUTBOUND_MODE=test): everything goes to "
                   f"{settings.test_email_address or 'TEST_EMAIL_ADDRESS'} with [TEST] in the subject. To email "
                   "real partners set APP_ENV=prod, OUTBOUND_MODE=live and DATABASE_PATH=data/oceanair_dev.sqlite3 "
                   "in .env, then restart the app.", icon=":material/science:")
    theme.section("Sending mailboxes", f"the seller each lead is assigned to; at most {settings.daily_email_limit} "
                                       "a day per mailbox (DAILY_EMAIL_LIMIT)")
    owners = conn.execute("SELECT lo.language_code, u.id, u.full_name, u.email FROM language_owners lo"
                          " JOIN users u ON u.id=lo.user_id ORDER BY lo.language_code").fetchall()
    for r in owners:
        problem = messages.mailbox_problem(conn, r["id"])
        st.markdown(f"**{LANG_NAMES.get(r['language_code'], r['language_code'])}** · {html.escape(r['full_name'])} "
                    f"&lt;{html.escape(r['email'])}&gt; · {messages.sent_today(conn, r['id'])} sent today"
                    + (f" · :red[{html.escape(problem)}]" if problem else ""))
    if not user.can(Perm.SETTINGS_MANAGE):
        return
    theme.section("Go-live clean-up", "once, after switching off test mode; safe to run again")
    st.caption("Unlinks the [TEST] Gmail drafts made during testing from their approved emails, puts the banner a "
               "new email gets on every unsent first contact that has none, and takes Qatar out of the destination "
               "lists of unsent drafts (Qatar is a desert-safari option only). Approved emails that change go back "
               "to the Approval centre. Back up first: python -m app.cli backup")
    if st.button("Run the go-live clean-up", icon=":material/cleaning_services:",
                 disabled=settings.outbound_mode == "test",
                 help="Needs live mode (OUTBOUND_MODE=live): in test mode a new draft would be a [TEST] draft again."):
        unlinked = run_action(lambda: live_prep.reset_test_drafts(conn, settings, user), rerun=False)
        banners = run_action(lambda: live_prep.add_default_banners(conn, settings, user), rerun=False) \
            if unlinked is not None else None
        qatar = run_action(lambda: live_prep.fix_qatar_mentions(conn, settings, user), rerun=False) \
            if banners is not None else None
        if unlinked is not None and banners is not None and qatar is not None:
            st.success(f"{len(unlinked)} [TEST] drafts unlinked. Banner added to {len(banners['added'])} emails "
                       f"({sum(a['back_to_approval'] for a in banners['added'])} back in the Approval centre). "
                       f"Qatar taken out of {len(qatar['fixed'])} drafts.")
            for s in qatar["check"]:
                st.warning(f"#{s['id']} {s['company']}: {s['reason']}", icon=":material/travel_explore:")
            if unlinked:
                st.warning("Now delete these [TEST] drafts in Gmail. Do not send them: they are addressed to you.\n\n"
                           + "\n".join(f"- #{r['id']} {r['company']}: in {r['mailbox']}" for r in unlinked))
            for s in banners["skipped"]:
                st.caption(f"#{s['id']} {s['company']}: {s['reason']}")
    theme.section("New banners for emails already in Gmail Drafts", "after approving new banners")
    waiting = conn.execute("SELECT COUNT(*) FROM messages WHERE channel='email' AND status='approved'"
                           " AND gmail_draft_id IS NOT NULL").fetchone()[0]
    st.caption(f"{waiting} approved email(s) are waiting in Gmail Drafts with the banners of the day they were placed "
               "there. This deletes each of those drafts in the seller's Gmail and puts a new one there with "
               "today's approved banners (and the partner's name on them). The text and the approval do not change; "
               "a draft already sent from Gmail is left alone. Approve the banners on Creative assets first.")
    if st.button("Replace Gmail drafts with the new banners", icon=":material/autorenew:", disabled=not waiting
                 or settings.outbound_mode == "test",
                 help="Needs live mode (OUTBOUND_MODE=live)."):
        r = run_action(lambda: live_prep.replace_gmail_drafts(conn, settings, user,
                                                               lambda uid: mail_provider(settings, uid)), rerun=False)
        if r is not None:
            st.success(f"{len(r['replaced'])} Gmail draft(s) replaced.")
            for s in r["skipped"]:
                st.warning(f"#{s['id']} {s['company']}: {s['reason']}")
