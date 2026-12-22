"""Outreach: drafts, approval centre, outbox, follow-ups, inbox."""
from __future__ import annotations

from datetime import datetime

import streamlit as st

from app import followups as follow, inbox, messages, outreach_control
from app.rbac import Perm
from ui import theme
from ui.common import (LANG_NAMES, flash, mail_provider, model, report_auto_draft, report_send, run_action,
                       table, users)
from ui.draft_panel import approval_card, approve_bar, draft_editor, drafts_bar, preview, send_confirm


def render(conn, settings, user) -> None:
    # The mailboxes that matter here: a seller's own; for the System Owner, the sellers' (never his own).
    boxes = messages.seller_mailboxes(conn, user)
    problems = [p for p in (messages.mailbox_problem(conn, uid) for uid in boxes) if p]
    names = users(conn)
    theme.page_header("Outreach", "Draft, approve and send: every message is approved before it reaches a partner.",
                      theme.sending_chips(settings, not problems if boxes else None,
                                          ", ".join(names.get(uid, "?") for uid in boxes)))
    flash()
    for p in problems:
        st.caption(p)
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


def approval_centre(conn, settings, user, queue) -> None:
    if not queue:
        st.info("Nothing is waiting for approval.", icon=":material/task_alt:")
        return
    mine = [q for q in queue if q["can_approve"]]
    if len(mine) >= 2:
        with st.container(border=True):
            approve_bar(conn, settings, user, mine, key="approve_all",
                        title=f"**All {len(mine)} you can approve** · oldest first · a message with failing checks is skipped",
                        run=lambda send, progress: messages.approve_all(
                            conn, settings, user, send=send, progress=progress,
                            provider_for=lambda uid: mail_provider(settings, uid)))
    for q in queue:
        with st.expander(f"#{q['id']} · {q['company']} · {q['kind'].replace('_', ' ')} · "
                         f"{LANG_NAMES.get(q['language_code'], q['language_code'])} · by {q['author']}",
                         expanded=q["can_approve"]):
            approval_card(conn, settings, user, q)


def drafts(conn, settings, user) -> None:
    rows = conn.execute("SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
                        " WHERE m.status IN ('draft','changes_requested','rejected','failed')"
                        + ("" if user.can(Perm.MESSAGES_APPROVE) else " AND m.created_by=?")
                        + " ORDER BY m.updated_at DESC", () if user.can(Perm.MESSAGES_APPROVE) else (user.id,)).fetchall()
    if not rows:
        st.info("No drafts. Create one from a company page.", icon=":material/edit_note:")
        return
    drafts_bar(conn, settings, user, rows, key="my_drafts")
    labels = {f"#{r['id']} · {r['company']} · {r['status']} · {r['channel']}": r for r in rows}
    draft_editor(conn, settings, user, labels[st.selectbox("Draft", list(labels))])


def _check_gmail(conn, settings, user) -> None:
    """"Check Gmail": what happened to the emails placed in Gmail Drafts (messages.sync_gmail_drafts)."""
    with st.spinner("Looking in Gmail…"):
        r = run_action(lambda: messages.sync_gmail_drafts(
            conn, settings, user, lambda uid: mail_provider(settings, uid)), rerun=False)
    if r is None:
        return
    line = lambda x: f"- #{x['id']} {x['company']}" + (f": {x['note']}" if x["note"] else "")   # noqa: E731
    parts = []
    if r["sent"]:
        parts.append(f"{len(r['sent'])} sent, now recorded:\n\n" + "\n".join(map(line, r["sent"])))
    if r["deleted"]:
        parts.append(f"{len(r['deleted'])} deleted in Gmail and never sent, so cancelled here. These companies can "
                     "get a new first email:\n\n" + "\n".join(map(line, r["deleted"])))
    if r["waiting"]:
        parts.append(f"{len(r['waiting'])} not sent yet.")
    st.session_state["flash"] = "Gmail checked. " + ("\n\n".join(parts) or "Nothing was waiting there.")
    if r["skipped"]:
        st.session_state["flash_warning"] = "Could not check:\n\n" + "\n".join(map(line, r["skipped"]))
    st.rerun()


def outbox(conn, settings, user) -> None:
    mine = " AND c.assigned_user_id=?" if user.role_code == "sales_agent" else ""
    rows = conn.execute("SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
                        " WHERE m.status IN ('approved','failed')" + mine + " ORDER BY m.approved_at",
                        (user.id,) if mine else ()).fetchall()
    if not rows:
        st.info("No approved messages waiting to be sent.", icon=":material/outbox:")
        return
    paused = outreach_control.status(conn)
    if paused:
        st.error(f"All outreach is stopped ({paused['reason']}). Nothing can be placed in Gmail until the "
                 "System Owner resumes it (Settings → Stop all outreach).", icon=":material/pan_tool:")
    seller_by_id = {m["id"]: messages.seller_of(conn, m) for m in rows}
    sellers = {s["id"]: s["full_name"] for s in seller_by_id.values() if s}
    if sellers:
        st.caption(" · ".join(f"{name}: {messages.sent_today(conn, uid)} of {settings.daily_email_limit} sent today"
                              for uid, name in sellers.items())
                   + ". Emails sent by hand from Gmail count once recorded here; the app cannot block them.")
    in_gmail = sum(1 for m in rows if m["gmail_draft_id"])
    if user.can(Perm.MESSAGES_SEND) and any(m["gmail_draft_id"] or m["rfc822_message_id"] for m in rows):
        with st.container(border=True):
            st.markdown(f"**{in_gmail} waiting in Gmail Drafts** · some may already be sent or deleted there")
            if st.button("Check Gmail", key="check_gmail", type="primary", icon=":material/sync:",
                         help="Reads the seller's Gmail and changes nothing in it. A sent email is recorded, so "
                              "that company is never written to again. A deleted one is cancelled here."):
                _check_gmail(conn, settings, user)
    for m in rows:
        seller = seller_by_id[m["id"]]["full_name"] if seller_by_id[m["id"]] else None
        where = "in Gmail Drafts" if m["gmail_draft_id"] else m["status"]
        with st.expander(f"#{m['id']} · {m['company']} · {m['channel']} · {where} · from: {seller or 'nobody yet'}"):
            preview(conn, m, settings)
            if m["send_error"]:
                st.error(m["send_error"])
            if not user.can(Perm.MESSAGES_SEND):
                continue
            if m["channel"] == "email" and not m["gmail_draft_id"]:
                confirmed = send_confirm(conn, settings, user, m, key=f"oc{m['id']}")
                if confirmed is not None and st.button(
                        "Send now", key=f"{theme.DANGER}sn{m['id']}", icon=":material/send:", disabled=not confirmed):
                    report_send(run_action(lambda: messages.send_from_app(
                        conn, settings, user, m["id"], lambda uid: mail_provider(settings, uid)), rerun=False))
            if ((m["gmail_draft_id"] or m["status"] == "approved") and st.button(
                    "Take it back", key=f"tb{m['id']}", icon=":material/undo:",
                    help="Deletes the Gmail draft, if there is one, and makes this an editable draft again. "
                         "Do this before changing or cancelling it.")):
                r = run_action(lambda: messages.take_back(
                    conn, settings, user, m["id"], lambda uid: mail_provider(settings, uid)), rerun=False)
                if r:
                    st.session_state["flash"] = (
                        "Taken back. It is under My drafts: change it, or cancel it." if r == "taken_back"
                        else "Too late to take it back: it was already sent from Gmail. That is now recorded.")
                    st.rerun()
            other = messages.sender_refusal(conn, user, m)
            if other:
                st.info(other)
                if (m["channel"] == "email" and not m["gmail_draft_id"] and m["status"] == "approved"
                        and user.can(Perm.MESSAGES_APPROVE)
                        and seller and st.button(f"Put it in {seller}'s Gmail Drafts", key=f"autodraft{m['id']}",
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


def _when(moment: str) -> str:
    """'2026-12-28T10:00:00Z' -> 'Mon 28 Dec, 10:00 UTC'."""
    return datetime.strptime(moment, "%Y-%m-%dT%H:%M:%SZ").strftime("%a %d %b, %H:%M UTC")


def _follow_ups_now(conn, settings) -> None:
    with st.spinner("Reading Gmail, then sending what is due…"):
        r = run_action(lambda: follow.check(conn, settings, lambda uid: mail_provider(settings, uid),
                                            model(settings, "light")), rerun=False)
    if r is None:
        return
    line = lambda x: f"- {x['company']}" + (f": {x['note']}" if x["note"] else "")   # noqa: E731
    parts = [f"{len(r[key])} {title}:\n\n" + "\n".join(map(line, r[key])) for key, title in
             (("sent", "sent"), ("cancelled", "not needed any more"), ("waiting", "still waiting")) if r[key]]
    st.session_state["flash"] = "\n\n".join(parts) or "No follow-up is due yet."
    if r["problems"]:
        st.session_state["flash_warning"] = "\n\n".join(r["problems"])
    st.rerun()


def followups(conn, settings, user) -> None:
    actions = st.container(horizontal=True)
    if messages.seller_mailboxes(conn, user) and actions.button("Check inbox for replies", icon=":material/inbox:"):
        r = run_action(lambda: inbox.sync_all_replies(conn, settings, user, lambda uid: mail_provider(settings, uid),
                                                      model(settings, "light")), rerun=False)
        if r:
            st.success(f"{r['new']} new replies ({r['unsubscribe']} opt-outs, {r['bounce']} bounces).")
            for p in r["problems"]:
                st.warning(p, icon=":material/link_off:")
    if user.can(Perm.MESSAGES_SEND_DIRECT) and settings.followup_business_days and actions.button(
            "Send due follow-ups now", key="followups_now", icon=":material/schedule_send:",
            help="The app does this by itself while it is open. Gmail is read first: a company that answered gets nothing."):
        _follow_ups_now(conn, settings)
    n = settings.followup_business_days
    theme.section("Planned follow-ups", f"one per company, {n} business days after the first email; cancelled when they "
                                        "reply" if n else "switched off (FOLLOWUP_BUSINESS_DAYS=0)")
    last = follow.last_check(conn)
    if last and last["problem"]:
        st.warning(f"The last check ({_when(last['at'])}) had a problem: {last['problem']}", icon=":material/error:")
    elif n:
        st.caption("Sent automatically from the seller's Gmail while this app is open on this computer; if it is closed, "
                   "on the next business day it is open. " + (f"Last check: {_when(last['at'])}." if last else "No check yet."))
    rows = follow.planned(conn, user)
    if not rows:
        st.info("No follow-up is planned.", icon=":material/task_alt:")
    for f in rows:
        with st.expander(f"{f['company']} · {_when(f['due_at'])} · to {f['sent_to']}", icon=":material/schedule_send:"):
            st.caption(f"First email: “{f['subject']}”, sent on {f['sent_at'][:10]} from {f['sent_from']}")
            st.text(f["follow_up_body"])
            if st.button("Do not send it", key=f"{theme.DANGER}fu{f['id']}", icon=":material/close:"):
                run_action(lambda: follow.cancel(conn, settings, user, f["id"]), f"No follow-up for {f['company']}.")
    done = conn.execute("SELECT c.name AS company, f.status, f.cancel_reason AS reason, f.due_at, s.sent_at FROM follow_ups f"
                        " JOIN messages m ON m.id=f.message_id JOIN companies c ON c.id=m.company_id LEFT JOIN messages s"
                        " ON s.id=f.draft_message_id WHERE f.status != 'scheduled' ORDER BY f.id DESC LIMIT 50").fetchall()
    if done:
        with st.expander("Sent and cancelled follow-ups", icon=":material/history:"):
            table(done)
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
