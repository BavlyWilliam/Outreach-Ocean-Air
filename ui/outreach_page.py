"""Outreach: drafts, approval centre, outbox, follow-ups, inbox."""
from __future__ import annotations

import json

import streamlit as st

from app import banners, inbox, language, messages, outreach_control
from app.mail import gmail_token_path
from app.rbac import Perm
from ui import theme
from ui.common import (LANG_NAMES, flash, mail_provider, model, report_auto_draft, report_send, run_action,
                       table)


def render(conn, settings, user) -> None:
    connected = gmail_token_path(user.id).exists()
    theme.page_header("Outreach", "Draft, approve and send: every message is approved before it reaches a partner.",
                      theme.sending_chips(settings, connected))
    flash()
    if not connected:
        st.caption("To connect Gmail, in the terminal: python -m app.cli gmail-connect")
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


def _preview(conn, m, settings) -> None:
    chips = [theme.chip(m["channel"], "brand", {"email": "mail", "whatsapp": "chat", "linkedin": "work"}.get(
                 m["channel"], "send")),
             theme.chip(m["kind"].replace("_", " "), "", "label"),
             theme.chip(LANG_NAMES.get(m["language_code"], m["language_code"]), "", "translate"),
             theme.chip(f"v{m['version']}", "", "history")]
    if m["ai_generated"]:
        chips.append(theme.chip("AI draft", "warn", "auto_awesome"))
    st.html(f'<div class="oa-chips" style="margin:0 0 .3rem">{"".join(chips)}</div>')
    contact = conn.execute("SELECT * FROM contacts WHERE id=?", (m["contact_id"],)).fetchone() if m["contact_id"] else None
    if contact:
        st.caption(f"To: {contact['full_name'] or ''} {contact['email'] or contact['phone_e164'] or ''}")
    for a in conn.execute("SELECT a.* FROM creative_assets a JOIN message_assets ma ON ma.asset_id=a.id"
                          " WHERE ma.message_id=?", (m["id"],)):
        st.image(str(banners.for_message(conn, m, a, enabled=settings.banner_company_name)), width=600)
    if m["subject"]:
        st.write(f"**Subject:** {m['subject']}")
    st.text(m["body"])
    if m["channel"] == "email":
        st.caption("Added automatically: signature and “" + language.opt_out_line(m["language_code"]) + "”")
    for c in json.loads(m["checks_json"]):
        {"error": st.error, "warning": st.warning}.get(c["severity"], st.caption)(c["message"])


def approval_centre(conn, settings, user, queue) -> None:
    if not queue:
        st.info("Nothing is waiting for approval.", icon=":material/task_alt:")
        return
    _approve_all_bar(conn, settings, user, queue)
    for q in queue:
        with st.expander(f"#{q['id']} · {q['company']} · {q['kind'].replace('_', ' ')} · "
                         f"{LANG_NAMES.get(q['language_code'], q['language_code'])} · by {q['author']}",
                         expanded=q["can_approve"]):
            _preview(conn, q, settings)
            if not q["can_approve"]:
                st.info(q["why_not"])
                continue
            comment = st.text_input("Comment (required to reject or request changes)", key=f"cm{q['id']}")
            confirmed = _send_confirm(conn, settings, user, q, key=f"sc{q['id']}")
            row = st.container(horizontal=True)
            if row.button("Approve → Gmail Drafts" if q["channel"] == "email" else "Approve", key=f"ap{q['id']}",
                          type="primary", icon=":material/check:",
                          help="Approve. An email goes to the seller's Gmail Drafts and is sent from Gmail."):
                # Approve, then (AUTO_GMAIL_DRAFT_ON_APPROVE) place it in the seller's Gmail Drafts.
                report_auto_draft(run_action(lambda: messages.approve_and_place_draft(
                    conn, settings, user, q["id"], comment,
                    provider_for=lambda uid: mail_provider(settings, uid)), rerun=False))
            if confirmed is not None and row.button(
                    "Approve and send", key=f"{theme.DANGER}as{q['id']}", icon=":material/send:",
                    disabled=not confirmed, help="Approve and send it now from the seller's mailbox."):
                report_send(run_action(lambda: messages.approve_and_send(
                    conn, settings, user, q["id"], comment,
                    provider_for=lambda uid: mail_provider(settings, uid)), rerun=False))
            if row.button("Request changes", key=f"rc{q['id']}", icon=":material/undo:"):
                run_action(lambda: messages.request_changes(conn, settings, user, q["id"], comment), "Sent back.")
            if row.button("Reject", key=f"{theme.DANGER}rj{q['id']}", icon=":material/close:"):
                run_action(lambda: messages.reject(conn, settings, user, q["id"], comment), "Rejected.")


def _approve_all_bar(conn, settings, user, queue) -> None:
    """Two buttons for the whole queue: approve everything into Gmail Drafts, or (owner)
    approve and send every email now."""
    mine = [q for q in queue if q["can_approve"]]
    if len(mine) < 2:
        return
    emails = [q for q in mine if q["channel"] == "email"]
    with st.container(border=True):
        st.markdown(f"**All {len(mine)} you can approve** · oldest first · a message with failing checks is skipped")
        bar = st.container(horizontal=True, vertical_alignment="center")
        drafts_clicked = bar.button(f"Approve all {len(mine)} → Gmail Drafts", key="approve_all_drafts",
                                    icon=":material/done_all:")
        send_clicked, sure = False, False
        if user.can(Perm.MESSAGES_SEND_DIRECT) and emails:
            where = (f"to the test address {settings.test_email_address}" if settings.outbound_mode == "test"
                     else "to the real partners")
            sure = bar.checkbox(f"Send {len(emails)} emails now {where}, from each seller's mailbox "
                                f"(max {settings.daily_email_limit} a day, {settings.send_gap_seconds:g} s apart)",
                                key="approve_all_send_sure")
            send_clicked = bar.button(f"Approve all and send {len(emails)}", key=f"{theme.DANGER}approve_all_send",
                                      icon=":material/send:", disabled=not sure)
    if not (drafts_clicked or send_clicked):
        return
    bar_ui = st.progress(0.0, text="Starting…")
    result = run_action(lambda: messages.approve_all(
        conn, settings, user, send=send_clicked, provider_for=lambda uid: mail_provider(settings, uid),
        progress=lambda done, total, text: bar_ui.progress(done / max(total, 1), text=text)), rerun=False)
    if result is None:
        return
    done = (f"{len(result['sent'])} sent" if send_clicked
            else f"{len(result['approved'])} approved, {len(result['drafted'])} placed in Gmail Drafts")
    st.session_state["flash"] = f"Approve all: {done}."
    if result["skipped"]:
        st.session_state["flash_warning"] = "Not done:\n\n" + "\n".join(
            f"- #{s['id']} {s['company']}: {s['reason']}" for s in result["skipped"])
    st.rerun()


def _send_confirm(conn, settings, user, m, key: str) -> bool | None:
    """The confirm box shown before the app sends an email itself ("Approve and send").
    None = not offered here (not the owner, not an email); otherwise whether the user
    ticked the box (always False while something blocks the send)."""
    if m["channel"] != "email" or not user.can(Perm.MESSAGES_SEND_DIRECT):
        return None
    p = messages.delivery_preview(conn, settings, m["id"])
    if p["problem"]:
        st.caption(f"Approve and send is not possible: {p['problem']}")
        return False
    label = f"Send it now to {p['to']} from {p['seller']} <{p['mailbox']}>"
    if settings.outbound_mode == "test":
        label += " (test mode: to the test address, with [TEST] in the subject)"
    return st.checkbox(label, key=key)


def drafts(conn, settings, user) -> None:
    rows = conn.execute("SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
                        " WHERE m.status IN ('draft','changes_requested','rejected','failed')"
                        + ("" if user.can(Perm.MESSAGES_APPROVE) else " AND m.created_by=?")
                        + " ORDER BY m.updated_at DESC", () if user.can(Perm.MESSAGES_APPROVE) else (user.id,)).fetchall()
    if not rows:
        st.info("No drafts. Create one from a company page.", icon=":material/edit_note:")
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
        row = st.container(horizontal=True)
        with row:
            save = st.form_submit_button("Save changes", icon=":material/save:")
            submit = st.form_submit_button("Submit for approval", type="primary", icon=":material/send:")
        if save:
            run_action(lambda: messages.edit(conn, settings, user, m["id"], subject=subject, body=body,
                                             asset_ids=chosen), "Saved as a new version.")
        if submit:
            run_action(lambda: messages.submit(conn, settings, user, m["id"]), "Submitted for approval.")
    theme.section("Preview")
    with st.container(border=True):
        _preview(conn, m, settings)
    if st.button("Cancel this draft", key=f"{theme.DANGER}cx{m['id']}", icon=":material/delete:"):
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
        st.info("No approved messages waiting to be sent.", icon=":material/outbox:")
        return
    paused = outreach_control.status(conn)
    if paused:
        st.error(f"All outreach is stopped ({paused['reason']}). Nothing can be placed in Gmail until the "
                 "System Owner resumes it (Settings → Stop all outreach).", icon=":material/pan_tool:")
    sellers = {r["assigned_user_id"]: r["full_name"] for r in conn.execute(
        "SELECT DISTINCT c.assigned_user_id, u.full_name FROM messages m JOIN companies c ON c.id=m.company_id"
        " JOIN users u ON u.id=c.assigned_user_id WHERE m.status IN ('approved','failed')")}
    st.caption(" · ".join(f"{name}: {messages.sent_today(conn, uid)} of {settings.daily_email_limit} sent today"
                          for uid, name in sellers.items())
               + ". Emails sent by hand from Gmail count once recorded here; the app cannot block them.")
    for m in rows:
        with st.expander(f"#{m['id']} · {m['company']} · {m['channel']} · {m['status']}"
                         f" · seller: {m['seller'] or 'shared pool'}"):
            _preview(conn, m, settings)
            if m["send_error"]:
                st.error(m["send_error"])
            if not user.can(Perm.MESSAGES_SEND):
                continue
            if m["channel"] == "email" and not m["gmail_draft_id"]:
                confirmed = _send_confirm(conn, settings, user, m, key=f"oc{m['id']}")
                if confirmed is not None and st.button(
                        "Send now", key=f"{theme.DANGER}sn{m['id']}", icon=":material/send:", disabled=not confirmed):
                    report_send(run_action(lambda: messages.send_from_app(
                        conn, settings, user, m["id"], lambda uid: mail_provider(settings, uid)), rerun=False))
            other = messages.sender_refusal(conn, user, m)
            if other:
                st.info(other)
                if (m["channel"] == "email" and not m["gmail_draft_id"] and m["status"] == "approved"
                        and user.can(Perm.MESSAGES_APPROVE)
                        and st.button(f"Put it in {m['seller']}'s Gmail drafts", key=f"autodraft{m['id']}",
                                      icon=":material/drafts:")):
                    report_auto_draft(messages.auto_gmail_draft(
                        conn, settings, user, m["id"], lambda uid: mail_provider(settings, uid)),
                        approved_text="Already approved.")
                continue
            if m["channel"] == "email":
                if m["gmail_draft_id"]:
                    st.link_button("Open Gmail draft", messages.gmail_draft_url(m["gmail_draft_id"]), type="primary",
                                   icon=":material/open_in_new:")
                    st.caption("Review and send this message in Gmail. The app does not send it.")
                    if st.button("Check whether it was sent", key=f"syncdraft{m['id']}", icon=":material/sync:"):
                        found = run_action(
                            lambda: messages.confirm_gmail_sent(
                                conn, settings, user, m["id"], mail_provider(settings, user.id)),
                            rerun=False)
                        if found:
                            st.session_state["flash"] = "Gmail sent copy recorded in Ocean Air."
                            st.rerun()
                        elif found is False:
                            st.info("No matching sent email found yet. Send the draft in Gmail, then check again.")
                elif st.button("Create Gmail draft", key=f"draftmail{m['id']}", type="primary",
                               icon=":material/drafts:"):
                    run_action(lambda: messages.create_gmail_draft(
                        conn, settings, user, m["id"], mail_provider(settings, user.id)),
                        "Gmail draft created. Open it here, review it, and send it from Gmail.")
            else:
                if m["channel"] == "whatsapp":
                    try:
                        st.link_button("Open in WhatsApp", messages.whatsapp_link(conn, m["id"]), type="primary",
                                       icon=":material/chat:")
                    except Exception as e:
                        st.error(str(e))
                else:
                    st.code(m["body"])
                    st.caption("Copy this into LinkedIn yourself, then record it.")
                note = st.text_input("Note (optional)", key=f"nt{m['id']}")
                if st.button("I sent it", key=f"ms{m['id']}", icon=":material/done_all:"):
                    run_action(lambda: messages.mark_sent_manually(conn, settings, user, m["id"], note), "Recorded.")


def followups(conn, settings, user) -> None:
    actions = st.container(horizontal=True)
    if actions.button("Check inbox for replies", icon=":material/inbox:"):
        r = run_action(lambda: inbox.sync_replies(conn, settings, mail_provider(settings, user.id), model(settings, "light")),
                       rerun=False)
        if r:
            st.success(f"{r['new']} new replies ({r['unsubscribe']} opt-outs, {r['bounce']} bounces).")
    if actions.button("Draft due follow-ups", type="primary", icon=":material/edit_note:"):
        r = run_action(lambda: inbox.run_due_follow_ups(conn, settings, user, model(settings)), rerun=False)
        if r:
            st.success(f"{r['drafted']} follow-up drafts created, {r['cancelled']} cancelled.")
    theme.section("Scheduled follow-ups", "max two per first contact; they stop when the partner replies")
    table(conn.execute("SELECT f.id, c.name AS company, f.step, f.due_at, f.status, f.cancel_reason,"
                       " f.draft_message_id FROM follow_ups f JOIN messages m ON m.id=f.message_id"
                       " JOIN companies c ON c.id=m.company_id ORDER BY f.due_at").fetchall())
    theme.section("Latest replies")
    replies = conn.execute("SELECT i.id, c.name AS company, i.occurred_at, i.from_address, i.subject,"
                           " i.classification, i.classified_by FROM interactions i JOIN companies c"
                           " ON c.id=i.company_id WHERE i.direction='inbound' ORDER BY i.occurred_at DESC"
                           " LIMIT 50").fetchall()
    table(replies, "No replies yet.")
    if replies:
        ids = {r["id"]: f"{r['company']} · {r['subject']}" for r in replies}
        c1, c2, c3 = st.columns(3, vertical_alignment="bottom")
        rid = c1.selectbox("Correct a classification", list(ids), format_func=ids.get)
        label = c2.selectbox("Label", ["interested", "info_request", "not_interested", "out_of_office",
                                       "unsubscribe", "other"])
        if c3.button("Save label", icon=":material/save:"):
            run_action(lambda: inbox.classify_manually(conn, settings, user, rid, label), "Saved.")
