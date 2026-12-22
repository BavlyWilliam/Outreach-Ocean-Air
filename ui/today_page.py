"""Today: what needs me now, in one place."""
from __future__ import annotations

import html

import streamlit as st

from app import followups, outreach_control, today
from app.rbac import Perm
from ui import theme
from ui.common import flash, run_action, table


def render(conn, settings, user) -> None:
    items = today.build(conn, user)
    sends_outreach = items["to_gmail"] or conn.execute(
        "SELECT 1 FROM language_owners WHERE user_id=?", (user.id,)).fetchone()
    chips = theme.sending_chips(settings, items["gmail_connected"] if user.can(Perm.MESSAGES_SEND) and sends_outreach
                                else None)
    theme.page_header("Today", "What needs you now, in one place. Each card says where to act.", chips)
    flash()
    paused_banner(conn, settings, user, items["paused"])
    if user.can(Perm.MESSAGES_SEND) and sends_outreach and not items["gmail_connected"]:
        st.warning(f"Your Gmail is not connected yet, so approved emails cannot go into your Drafts. "
                   f"In the terminal: python -m app.cli gmail-connect (sign in as {user.email}).",
                   icon=":material/link_off:")
    if settings.outbound_mode == "test" and not settings.test_email_address:
        st.warning("Test mode, but TEST_EMAIL_ADDRESS is empty in .env, so no Gmail draft can be created. "
                   "Set it (e.g. TEST_EMAIL_ADDRESS=bavlywilliamwork@gmail.com) and restart the app.",
                   icon=":material/warning:")
    last = followups.last_check(conn) if settings.followup_business_days and user.can(Perm.MESSAGES_SEND) else None
    if last and last["problem"]:
        st.warning(f"The automatic follow-ups had a problem: {last['problem']}", icon=":material/schedule_send:")
    if today.total(items) == 0:
        st.success("Nothing needs you right now.", icon=":material/task_alt:")
        return
    for key, title, where in today.SECTIONS:
        rows = items[key]
        if not rows:
            continue
        with st.container(border=True, key=f"today_{key}"):
            head = st.container(horizontal=True, vertical_alignment="center")
            path = " <span class='oa-ico'>chevron_right</span> ".join(
                f"<b>{html.escape(p)}</b>" if i == 0 else html.escape(p) for i, p in enumerate(where.split(" → ")))
            head.html(f'<div class="oa-card-head"><div class="oa-card-title">{html.escape(title)}'
                      f'<span class="oa-count">{len(rows)}</span></div>'
                      f'<div class="oa-where"><span class="oa-ico">near_me</span>Where: {path}</div></div>')
            with head:
                theme.open_page_button(where.split(" → ")[0], key=f"go_{key}")
            table(rows)


def paused_banner(conn, settings, user, paused: dict | None) -> None:
    if paused:
        st.error(f"All outreach is stopped by {paused['by']} since {paused['since']}: {paused['reason']}. "
                 "Nothing can be placed in Gmail or opened in WhatsApp. Do not send emails already in Gmail Drafts.",
                 icon=":material/pan_tool:")
        if user.can(Perm.SETTINGS_MANAGE) and st.button("Resume outreach", type="primary",
                                                        icon=":material/play_arrow:"):
            run_action(lambda: outreach_control.resume(conn, settings, user), "Outreach resumed.")


def stop_switch(conn, settings, user) -> None:
    """The switch itself, shown in Settings."""
    paused = outreach_control.status(conn)
    st.caption("Stops everything that reaches a prospect: no email is placed in Gmail Drafts and no WhatsApp "
               "link opens. Drafting and approving keep working. Anyone who can send may stop it; only the "
               "System Owner can resume. Emails already in Gmail Drafts are not removed.")
    if paused:
        paused_banner(conn, settings, user, paused)
        return
    if not (user.can(Perm.MESSAGES_SEND) or user.can(Perm.SETTINGS_MANAGE)):
        st.info("Outreach is running.", icon=":material/play_circle:")
        return
    with st.form("stop_outreach"):
        reason = st.text_input("Why? (everyone sees this)")
        if st.form_submit_button("Stop all outreach now", key=theme.DANGER + "stop_outreach",
                                 icon=":material/pan_tool:"):
            run_action(lambda: outreach_control.stop(conn, settings, user, reason), "All outreach is stopped.")
