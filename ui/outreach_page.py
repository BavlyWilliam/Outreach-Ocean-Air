"""Outreach: drafts, approval centre, outbox, follow-ups, inbox."""
from __future__ import annotations

import json

import streamlit as st

from app import inbox, language, messages, outreach_control
from app.config import PROJECT_ROOT
from app.mail import gmail_token_path
from app.rbac import Perm
from ui.common import LANG_NAMES, flash, mail_provider, model, run_action, table


def render(conn, settings, user) -> None:
    st.header("Outreach")
    flash()
    mode = settings.outbound_mode
    st.caption(f"Sending mode: **{mode}**" + (f" — every email goes to {settings.test_email_address or '(set TEST_EMAIL_ADDRESS)'}"
                                               if mode == "test" else " — emails go to the real partners")
               + f" · Gmail {'connected' if gmail_token_path(user.id).exists() else 'not connected (python -m app.cli gmail-connect)'}")
    queue = messages.approval_queue(conn, user)
    mine = [q for q in queue if q["can_approve"]]
    t_appr, t_drafts, t_out, t_fu, t_sent = st.tabs([f"Approval centre ({len(mine)})", "My drafts", "Outbox",
                                                     "Follow-ups and inbox", "Sent"])
    with t_appr:
        approval_centre(conn, settings, user, queue)
    with t_drafts:
        drafts(conn, settings, user)
    with t_out:
        outbox(conn, settings, user)
    with t_fu:
        followups(conn, settings, user)
    with t_sent:
        table(messages.list_messages(conn, user, status="sent"), "Nothing sent yet.")


def _preview(conn, m) -> None:
    st.write(f"**{m['channel']} · {m['kind']} · {LANG_NAMES.get(m['language_code'], m['language_code'])} · "
             f"v{m['version']}**" + (" · AI draft" if m["ai_generated"] else ""))
    contact = conn.execute("SELECT * FROM contacts WHERE id=?", (m["contact_id"],)).fetchone() if m["contact_id"] else None
    if contact:
        st.caption(f"To: {contact['full_name'] or ''} {contact['email'] or contact['phone_e164'] or ''}")
    for a in conn.execute("SELECT a.* FROM creative_assets a JOIN message_assets ma ON ma.asset_id=a.id"
                          " WHERE ma.message_id=?", (m["id"],)):
        st.image(str(PROJECT_ROOT / a["file_path"]), width=600)
    if m["subject"]:
        st.write(f"**Subject:** {m['subject']}")
    st.text(m["body"])
    if m["channel"] == "email":
        st.caption("Added automatically: signature and “" + language.opt_out_line(m["language_code"]) + "”")
    for c in json.loads(m["checks_json"]):
        {"error": st.error, "warning": st.warning}.get(c["severity"], st.caption)(c["message"])


def approval_centre(conn, settings, user, queue) -> None:
    if not queue:
        st.info("Nothing is waiting for approval.")
        return
    for q in queue:
        with st.expander(f"#{q['id']} · {q['company']} · {q['kind']} · {q['language_code']} · by {q['author']}",
                         expanded=q["can_approve"]):
            _preview(conn, q)
            if not q["can_approve"]:
                st.info(q["why_not"])
                continue
            comment = st.text_input("Comment (required to reject or request changes)", key=f"cm{q['id']}")
            b1, b2, b3 = st.columns(3)
            if b1.button("✅ Approve", key=f"ap{q['id']}"):
                run_action(lambda: messages.approve(conn, settings, user, q["id"], comment), "Approved.")
            if b2.button("↩ Request changes", key=f"rc{q['id']}"):
                run_action(lambda: messages.request_changes(conn, settings, user, q["id"], comment), "Sent back.")
            if b3.button("✖ Reject", key=f"rj{q['id']}"):
                run_action(lambda: messages.reject(conn, settings, user, q["id"], comment), "Rejected.")


def drafts(conn, settings, user) -> None:
    rows = conn.execute("SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
                        " WHERE m.status IN ('draft','changes_requested','rejected','failed')"
                        + ("" if user.can(Perm.MESSAGES_APPROVE) else " AND m.created_by=?")
                        + " ORDER BY m.updated_at DESC", () if user.can(Perm.MESSAGES_APPROVE) else (user.id,)).fetchall()
    if not rows:
        st.info("No drafts. Create one from a company page.")
        return
    labels = {f"#{r['id']} · {r['company']} · {r['status']} · {r['channel']}": r for r in rows}
    m = labels[st.selectbox("Draft", list(labels))]
    events = conn.execute("SELECT action, comment, occurred_at FROM approval_events WHERE entity_type='message'"
                          " AND entity_id=? ORDER BY id", (m["id"],)).fetchall()
    for e in events:
        if e["comment"]:
            st.caption(f"{e['occurred_at']} · {e['action']}: {e['comment']}")
    assets = {a["id"]: a["title"] for a in conn.execute(
        "SELECT id, title FROM creative_assets WHERE status='approved' AND (language_code=? OR language_code IS NULL)",
        (m["language_code"],))}
    current = [r[0] for r in conn.execute("SELECT asset_id FROM message_assets WHERE message_id=?", (m["id"],))]
    with st.form(f"edit{m['id']}"):
        subject = st.text_input("Subject", m["subject"] or "") if m["channel"] == "email" else None
        body = st.text_area("Message", m["body"], height=260)
        chosen = st.multiselect("Banners (approved creative assets)", list(assets), default=[a for a in current if a in assets],
                                format_func=assets.get) if m["channel"] == "email" else []
        c1, c2 = st.columns(2)
        if c1.form_submit_button("Save changes"):
            run_action(lambda: messages.edit(conn, settings, user, m["id"], subject=subject, body=body,
                                             asset_ids=chosen), "Saved as a new version.")
        if c2.form_submit_button("Submit for approval"):
            run_action(lambda: messages.submit(conn, settings, user, m["id"]), "Submitted for approval.")
    _preview(conn, m)
    if st.button("Cancel this draft", key=f"cx{m['id']}"):
        run_action(lambda: messages.cancel(conn, settings, user, m["id"]), "Cancelled.")
    with st.expander("Version history"):
        table(conn.execute("SELECT version, subject, body, edited_at FROM message_versions WHERE message_id=?"
                           " ORDER BY version DESC", (m["id"],)).fetchall())


def outbox(conn, settings, user) -> None:
    mine = " AND c.assigned_user_id=?" if user.role_code == "sales_agent" else ""
    rows = conn.execute("SELECT m.*, c.name AS company, u.full_name AS seller FROM messages m"
                        " JOIN companies c ON c.id=m.company_id LEFT JOIN users u ON u.id=c.assigned_user_id"
                        " WHERE m.status IN ('approved','failed')" + mine + " ORDER BY m.approved_at",
                        (user.id,) if mine else ()).fetchall()
    if not rows:
        st.info("No approved messages waiting to be sent.")
        return
    paused = outreach_control.status(conn)
    if paused:
        st.error(f"All outreach is stopped ({paused['reason']}). Nothing can be placed in Gmail until the "
                 "System Owner resumes it (Settings → Stop all outreach).")
    st.caption(f"Recorded by Ocean Air today: {messages.sent_today(conn, user.id)} of "
               f"{settings.daily_email_limit}. Gmail sends are manual and cannot be blocked by this app.")
    for m in rows:
        with st.expander(f"#{m['id']} · {m['company']} · {m['channel']} · {m['status']}"
                         f" · seller: {m['seller'] or 'shared pool'}"):
            _preview(conn, m)
            if m["send_error"]:
                st.error(m["send_error"])
            if not user.can(Perm.MESSAGES_SEND):
                continue
            other = messages.sender_refusal(conn, user, m)
            if other:
                st.info(other)
                continue
            if m["channel"] == "email":
                if m["gmail_draft_id"]:
                    st.link_button("Open Gmail draft", messages.gmail_draft_url(m["gmail_draft_id"]))
                    st.caption("Review and send this message in Gmail. The app does not send it.")
                    if st.button("Check whether it was sent", key=f"syncdraft{m['id']}"):
                        found = run_action(
                            lambda: messages.confirm_gmail_sent(
                                conn, settings, user, m["id"], mail_provider(settings, user.id)),
                            rerun=False)
                        if found:
                            st.session_state["flash"] = "Gmail sent copy recorded in Ocean Air."
                            st.rerun()
                        elif found is False:
                            st.info("No matching sent email found yet. Send the draft in Gmail, then check again.")
                elif st.button("Create Gmail draft", key=f"draftmail{m['id']}"):
                    run_action(lambda: messages.create_gmail_draft(
                        conn, settings, user, m["id"], mail_provider(settings, user.id)),
                        "Gmail draft created. Open it here, review it, and send it from Gmail.")
            else:
                if m["channel"] == "whatsapp":
                    try:
                        st.link_button("Open in WhatsApp", messages.whatsapp_link(conn, m["id"]))
                    except Exception as e:
                        st.error(str(e))
                else:
                    st.code(m["body"])
                    st.caption("Copy this into LinkedIn yourself, then record it.")
                note = st.text_input("Note (optional)", key=f"nt{m['id']}")
                if st.button("I sent it", key=f"ms{m['id']}"):
                    run_action(lambda: messages.mark_sent_manually(conn, settings, user, m["id"], note), "Recorded.")


def followups(conn, settings, user) -> None:
    c1, c2 = st.columns(2)
    if c1.button("Check inbox for replies"):
        r = run_action(lambda: inbox.sync_replies(conn, settings, mail_provider(settings, user.id), model(settings, "light")),
                       rerun=False)
        if r:
            st.success(f"{r['new']} new replies ({r['unsubscribe']} opt-outs, {r['bounce']} bounces).")
    if c2.button("Draft due follow-ups"):
        r = run_action(lambda: inbox.run_due_follow_ups(conn, settings, user, model(settings)), rerun=False)
        if r:
            st.success(f"{r['drafted']} follow-up drafts created, {r['cancelled']} cancelled.")
    st.write("**Scheduled follow-ups** (max two per first contact; they stop when the partner replies)")
    table(conn.execute("SELECT f.id, c.name AS company, f.step, f.due_at, f.status, f.cancel_reason,"
                       " f.draft_message_id FROM follow_ups f JOIN messages m ON m.id=f.message_id"
                       " JOIN companies c ON c.id=m.company_id ORDER BY f.due_at").fetchall())
    st.write("**Latest replies**")
    replies = conn.execute("SELECT i.id, c.name AS company, i.occurred_at, i.from_address, i.subject,"
                           " i.classification, i.classified_by FROM interactions i JOIN companies c"
                           " ON c.id=i.company_id WHERE i.direction='inbound' ORDER BY i.occurred_at DESC"
                           " LIMIT 50").fetchall()
    table(replies, "No replies yet.")
    if replies:
        ids = {r["id"]: f"{r['company']} · {r['subject']}" for r in replies}
        c1, c2, c3 = st.columns(3)
        rid = c1.selectbox("Correct a classification", list(ids), format_func=ids.get)
        label = c2.selectbox("Label", ["interested", "info_request", "not_interested", "out_of_office",
                                       "unsubscribe", "other"])
        if c3.button("Save label"):
            run_action(lambda: inbox.classify_manually(conn, settings, user, rid, label), "Saved.")
