"""Messages on screen: the preview, the draft editor with its approve and send buttons, the card that
approves a submitted message, and the bar that approves many at once. Used by Outreach and by a
company's own page, so the same message has the same buttons everywhere."""
from __future__ import annotations

import json

import streamlit as st

from app import banners, language, messages
from app.rbac import Perm
from ui import theme
from ui.common import LANG_NAMES, mail_provider, report_auto_draft, report_many, report_send, run_action, table


def follow_up_when(settings) -> str:
    n = settings.followup_business_days
    return (f"sent automatically {n} business day{'s' if n != 1 else ''} after the first email, if they have not replied"
            if n else "follow-ups are switched off (FOLLOWUP_BUSINESS_DAYS=0), so this is not sent")


def preview(conn, m, settings) -> None:
    chips = [theme.chip(m["channel"], "brand", {"email": "mail", "whatsapp": "chat", "linkedin": "work"}.get(
                 m["channel"], "send")),
             theme.chip(m["kind"].replace("_", " "), "", "label"),
             theme.chip(LANG_NAMES.get(m["language_code"], m["language_code"]), "", "translate"),
             theme.chip(f"v{m['version']}", "", "history")]
    if m["ai_generated"]:
        chips.append(theme.chip("AI draft", "warn", "auto_awesome"))
    st.html(f'<div class="oa-chips" style="margin:0 0 .3rem">{"".join(chips)}</div>')
    contact = conn.execute("SELECT * FROM contacts WHERE id=?", (m["contact_id"],)).fetchone() if m["contact_id"] else None
    seller = messages.seller_of(conn, m)
    who = [f"From: {seller['full_name']}" + (f" <{seller['email']}>" if m["channel"] == "email" else "")
           if seller else "From: nobody yet"]
    if contact:
        who.append(f"To: {contact['full_name'] or ''} {contact['email'] or contact['phone_e164'] or ''}")
    st.caption(" · ".join(who))
    if not seller:
        st.error(messages.NO_SELLER)
    for a in conn.execute("SELECT a.* FROM creative_assets a JOIN message_assets ma ON ma.asset_id=a.id"
                          " WHERE ma.message_id=?", (m["id"],)):
        st.image(str(banners.for_message(conn, m, a, enabled=settings.banner_company_name)), width=600)
    if m["subject"]:
        st.write(f"**Subject:** {m['subject']}")
    st.text(m["body"])
    if m["channel"] == "email":
        st.caption("Added automatically: signature and “" + language.opt_out_line(m["language_code"]) + "”")
    if m["follow_up_body"]:
        with st.container(border=True):
            st.markdown(f"**Follow-up** · {follow_up_when(settings)}")
            st.text(m["follow_up_body"])
    for c in json.loads(m["checks_json"]):
        {"error": st.error, "warning": st.warning}.get(c["severity"], st.caption)(c["message"])


# ----------------------------------------------------------------- the confirm box before sending

def _send_label(conn, settings, user, m) -> tuple[str | None, str | None]:
    """(text of the confirm box, why it cannot be sent). (None, None) = sending is not offered here:
    not the owner, or not an email."""
    if m["channel"] != "email" or not user.can(Perm.MESSAGES_SEND_DIRECT):
        return None, None
    p = messages.delivery_preview(conn, settings, m["id"])
    if p["problem"]:
        return None, p["problem"]
    label = f"Send it now to {p['to']} from {p['seller']} <{p['mailbox']}>"
    if settings.outbound_mode == "test":
        label += " (test mode: to the test address, with [TEST] in the subject)"
    return label, None


def send_confirm(conn, settings, user, m, key: str) -> bool | None:
    """The confirm box shown before the app sends an email itself ("Approve and send").
    None = not offered here (not the owner, not an email); otherwise whether the user
    ticked the box (always False while something blocks the send)."""
    label, problem = _send_label(conn, settings, user, m)
    if problem:
        st.caption(f"Approve and send is not possible: {problem}")
        return False
    return st.checkbox(label, key=key) if label else None


# ----------------------------------------------------------------- one submitted message

def approval_card(conn, settings, user, q) -> None:
    """A message from messages.approval_queue(): its preview and the buttons that decide it."""
    preview(conn, q, settings)
    if not q["can_approve"]:
        st.info(q["why_not"])
        return
    provider_for = lambda uid: mail_provider(settings, uid)     # noqa: E731
    comment = st.text_input("Comment (required to reject or request changes)", key=f"cm{q['id']}")
    confirmed = send_confirm(conn, settings, user, q, key=f"sc{q['id']}")
    row = st.container(horizontal=True)
    if row.button("Approve → Gmail Drafts" if q["channel"] == "email" else "Approve", key=f"ap{q['id']}",
                  type="primary", icon=":material/check:",
                  help="Approve. An email goes to the seller's Gmail Drafts and is sent from Gmail."):
        # Approve, then (AUTO_GMAIL_DRAFT_ON_APPROVE) place it in the seller's Gmail Drafts.
        report_auto_draft(run_action(lambda: messages.approve_and_place_draft(
            conn, settings, user, q["id"], comment, provider_for=provider_for), rerun=False))
    if confirmed is not None and row.button(
            "Approve and send", key=f"{theme.DANGER}as{q['id']}", icon=":material/send:",
            disabled=not confirmed, help="Approve and send it now from the seller's mailbox."):
        report_send(run_action(lambda: messages.approve_and_send(
            conn, settings, user, q["id"], comment, provider_for=provider_for), rerun=False))
    if row.button("Request changes", key=f"rc{q['id']}", icon=":material/undo:"):
        run_action(lambda: messages.request_changes(conn, settings, user, q["id"], comment), "Sent back.")
    if row.button("Reject", key=f"{theme.DANGER}rj{q['id']}", icon=":material/close:"):
        run_action(lambda: messages.reject(conn, settings, user, q["id"], comment), "Rejected.")


# ----------------------------------------------------------------- one draft

def draft_editor(conn, settings, user, m) -> None:
    """Edit a draft, then submit it or (for people who may approve it) approve it to Gmail Drafts or
    send it. Every button first saves what is in the boxes, so the text on screen is the text that goes."""
    mid = m["id"]
    for e in conn.execute("SELECT action, comment, occurred_at FROM approval_events WHERE entity_type='message'"
                          " AND entity_id=? ORDER BY id", (mid,)):
        if e["comment"]:
            st.caption(f"{e['occurred_at']} · {e['action']}: {e['comment']}")
    assets = {a["id"]: a["title"] for a in conn.execute(
        "SELECT id, title FROM creative_assets WHERE status='approved' AND (language_code=? OR language_code IS NULL)",
        (m["language_code"],))}
    current = [r[0] for r in conn.execute("SELECT asset_id FROM message_assets WHERE message_id=?", (mid,))]
    if any(a not in assets for a in current):
        st.caption("A banner on this draft is no longer approved, so it will be left out.")
    is_email = m["channel"] == "email"
    refusal = messages.draft_refusal(conn, user, m)
    # Failing checks can be fixed in this form, so they do not hide the buttons; a missing right does.
    one_click = m["status"] in ("draft", "changes_requested") and (
        refusal is None or (user.can(Perm.MESSAGES_APPROVE_FIRST_CONTACT) or user.can(Perm.MESSAGES_APPROVE))
        and messages.has_failing_checks(m))
    label, problem = _send_label(conn, settings, user, m) if one_click else (None, None)
    to = {r["id"]: f"{r['full_name'] or ''} {r['email']}".strip() for r in conn.execute(
        "SELECT id, full_name, email FROM contacts WHERE company_id=? AND email IS NOT NULL AND email != '' ORDER BY id",
        (m["company_id"],))} if is_email else {}
    with st.form(f"edit{mid}"):
        contact = st.selectbox("To", list(to), format_func=to.get, index=list(to).index(m["contact_id"]),
                               key=f"dto{mid}") if m["contact_id"] in to else m["contact_id"]
        subject = st.text_input("Subject", m["subject"] or "") if is_email else m["subject"]
        body = st.text_area("Message", m["body"], height=260)
        with_follow_up = is_email and m["kind"] == "first_contact" and (settings.followup_business_days or m["follow_up_body"])
        follow_up = st.text_area(f"Follow-up: {follow_up_when(settings)}", m["follow_up_body"] or "", height=150,
                                 key=f"dfu{mid}v{m['version']}",
                                 help="The only reminder this company gets. Approving the email approves this text too. "
                                      "Empty it to send no follow-up.") if with_follow_up else ""
        chosen = st.multiselect("Banners (approved creative assets)", list(assets),
                                default=[a for a in current if a in assets], format_func=assets.get) if is_email else current
        # The key changes with the version: a tick is for the recipient and text it was given for.
        sure = st.checkbox(label, key=f"ds{mid}v{m['version']}") if label else False
        if problem:
            st.caption(f"Approve and send is not possible: {problem}")
        with st.container(horizontal=True):
            approve = one_click and st.form_submit_button(
                "Approve → Gmail Drafts" if is_email else "Approve", key=f"da{mid}", type="primary",
                icon=":material/check:", help="Approve. An email goes to the seller's Gmail Drafts and is sent from Gmail.")
            send = bool(label) and st.form_submit_button(
                "Approve and send", key=f"{theme.DANGER}dn{mid}", icon=":material/send:",
                help="Tick the box above first. It is approved and sent now, from the seller's mailbox.")
            submit = st.form_submit_button("Submit for approval", icon=":material/outgoing_mail:",
                                           type="secondary" if one_click else "primary")
            save = st.form_submit_button("Save changes", icon=":material/save:")
    if send and not sure:
        st.warning("Tick the “Send it now” box first.", icon=":material/check_box:")
        send = False

    def saved() -> None:
        if ((subject, body, contact, follow_up.strip()) != (m["subject"], m["body"], m["contact_id"], m["follow_up_body"] or "")
                or sorted(chosen) != sorted(current)):
            messages.edit(conn, settings, user, mid, subject=subject, body=body, asset_ids=chosen, contact_id=contact,
                          follow_up_body=follow_up)

    if send and contact != m["contact_id"]:       # the box named the old address: never send to another one
        run_action(saved, f"Saved, not sent: the recipient is now {to[contact]}. Tick the box again to send it.")
        send = False
    if save:
        run_action(saved, "Saved as a new version.")
    if submit:
        run_action(lambda: (saved(), messages.submit(conn, settings, user, mid)), "Submitted for approval.")
    if approve or send:
        def go():
            saved()
            return messages.approve_drafts(conn, settings, user, [mid], send=bool(send),
                                           provider_for=lambda uid: mail_provider(settings, uid))
        with st.spinner("Sending…" if send else "Approving…"):
            result = run_action(go, rerun=False)
        report_many(result, one=True)
    with st.expander("Preview, as the partner will see it", expanded=True, icon=":material/visibility:"):
        preview(conn, m, settings)
    if st.button("Cancel this draft", key=f"{theme.DANGER}cx{mid}", icon=":material/delete:"):
        run_action(lambda: messages.cancel(conn, settings, user, mid), "Cancelled.")
    with st.expander("Version history"):
        table(conn.execute("SELECT version, subject, body, follow_up_body, edited_at FROM message_versions WHERE message_id=?"
                           " ORDER BY version DESC", (mid,)).fetchall())


# ----------------------------------------------------------------- many at once

def approve_bar(conn, settings, user, rows, *, title: str, key: str, run) -> None:
    """Two buttons for many messages: approve everything into Gmail Drafts, or (owner) approve and send
    every email now. run(send, progress) does it and returns the lists of messages.approve_all()."""
    emails = [q for q in rows if q["channel"] == "email"]
    st.markdown(title)
    sellers = sorted({(s["full_name"], s["email"]) for s in (messages.seller_of(conn, q) for q in emails) if s})
    if sellers:
        st.caption("Gmail: " + ", ".join(f"{name} <{address}>" for name, address in sellers)
                   + (". Approving an email also approves the follow-up under it."
                      if any(q["follow_up_body"] for q in emails) else ""))
    bar = st.container(horizontal=True, vertical_alignment="center")
    drafts_clicked = bar.button(f"Approve all {len(rows)} → Gmail Drafts", key=f"{key}_drafts", type="primary",
                                icon=":material/done_all:")
    send_clicked = False
    if user.can(Perm.MESSAGES_SEND_DIRECT) and emails:
        where = (f"to the test address {settings.test_email_address}" if settings.outbound_mode == "test"
                 else "to the real partners")
        sure = bar.checkbox(f"Send {len(emails)} emails now {where}, from each seller's mailbox "
                            f"(max {settings.daily_email_limit} a day, {settings.send_gap_seconds:g} s apart)",
                            key=f"{key}_send_sure")
        send_clicked = bar.button(f"Approve all and send {len(emails)}", key=f"{theme.DANGER}{key}_send",
                                  icon=":material/send:", disabled=not sure)
    if not (drafts_clicked or send_clicked):
        return
    bar_ui = st.progress(0.0, text="Starting…")
    report_many(run_action(lambda: run(send_clicked, lambda done, total, text: bar_ui.progress(
        done / max(total, 1), text=text)), rerun=False))


def drafts_bar(conn, settings, user, rows, *, key: str) -> None:
    """Everything that is ready among these drafts, in one click: approve it (→ Gmail Drafts, or send
    now), or submit it when somebody else must approve it. Says which drafts are not ready, and why."""
    rows = [r for r in rows if r["status"] in ("draft", "changes_requested")]
    why = {r["id"]: messages.draft_refusal(conn, user, r) for r in rows}
    ready = [r for r in rows if why[r["id"]] is None]
    failing = [r for r in rows if messages.has_failing_checks(r)]
    for_others = [r for r in rows if why[r["id"]] is not None and not messages.has_failing_checks(r)]
    if len(ready) < 2 and len(for_others) < 2 and not failing:
        return
    with st.container(border=True, key=f"{key}_bar"):
        if len(ready) >= 2:
            approve_bar(conn, settings, user, ready, key=key,
                        title=f"**All {len(ready)} drafts that are ready** · read them first; each one is checked again",
                        run=lambda send, progress: messages.approve_drafts(
                            conn, settings, user, [r["id"] for r in ready], send=send, progress=progress,
                            provider_for=lambda uid: mail_provider(settings, uid)))
        if len(for_others) >= 2:
            st.caption(f"{len(for_others)} drafts need somebody else's approval.")
            if st.button(f"Submit all {len(for_others)} for approval", key=f"{key}_submit",
                         icon=":material/outgoing_mail:", type="secondary" if len(ready) >= 2 else "primary"):
                r = run_action(lambda: messages.submit_many(conn, settings, user, [x["id"] for x in for_others]),
                               rerun=False)
                if r is not None:
                    st.session_state["flash"] = f"{len(r['submitted'])} submitted for approval."
                    if r["skipped"]:
                        st.session_state["flash_warning"] = "Not submitted:\n\n" + "\n".join(
                            f"- #{x['id']} {x['company']}: {x['reason']}" for x in r["skipped"])
                    st.rerun()
        if failing:
            with st.expander(f"{len(failing)} not ready yet: open each one and fix it", icon=":material/error:"):
                for r in failing:
                    st.markdown(f"**#{r['id']} · {r['company']}**: " + " ".join(
                        c["message"] for c in json.loads(r["checks_json"]) if c["severity"] == "error"))
