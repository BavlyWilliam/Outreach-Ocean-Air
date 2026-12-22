"""Small helpers shared by the Streamlit pages."""
from __future__ import annotations

import re

import pandas as pd
import streamlit as st

from app.config import Settings

LANG_NAMES = {"es": "Spanish", "it": "Italian", "en": "English", "ar": "Arabic", "pt": "Portuguese (+ English)"}
MARKETS = {"ES_LATAM": "Spanish-speaking", "IT": "Italy", "UAE": "UAE", "BR": "Brazil"}

# Display only: database column names and values made readable in tables.
_COLUMN_NAMES = {"id": "ID", "grp": "Group", "pax": "Guests", "ai_generated": "AI draft", "role_code": "Role",
                 "is_active": "Active", "phone_e164": "Phone", "whatsapp_opt_in": "WhatsApp opt-in",
                 "required_level": "Approval level", "draft_message_id": "Draft ID"}
_WORDS = {"id": "ID", "url": "URL", "ai": "AI", "utc": "UTC", "csv": "CSV", "llm": "LLM", "whatsapp": "WhatsApp",
          "linkedin": "LinkedIn", "gmail": "Gmail", "b2b": "B2B", "en": "English"}
_ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$")
_CODE = re.compile(r"^[a-z]+(_[a-z]+)+$")   # first_contact, changes_requested, travel_agency


def _column_label(name: str) -> str:
    if name in _COLUMN_NAMES:
        return _COLUMN_NAMES[name]
    if not re.fullmatch(r"[a-z0-9_]+", name):
        return name[:1].upper() + name[1:]          # already written for people: "started (UTC)"
    base = re.sub(r"_(code|iso2|e164)$", "", name)
    words = [_WORDS.get(w, w) for w in base.split("_") if w]
    text = " ".join(words) or name
    return text[:1].upper() + text[1:]


def _cell(v):
    if isinstance(v, str):
        if _ISO_TIME.match(v):
            return f"{v[:10]} {v[11:16]}"           # 2026-12-07T17:51:05Z -> 2026-12-07 17:51 (UTC)
        if _CODE.match(v):
            return v.replace("_", " ")
    return v


def pretty_df(df: pd.DataFrame, *, values: bool = True) -> pd.DataFrame:
    """Readable column names, short UTC timestamps, codes without underscores, "—" for empty text.
    values=False renames the columns only (the audit log keeps exact codes and seconds)."""
    df = df.copy()
    for col in df.columns if values else ():
        s = df[col]
        if s.dtype == object or pd.api.types.is_string_dtype(s.dtype):   # pandas 3 stores text as "str"
            df[col] = s.map(_cell).where(s.notna(), "—")
    labels, seen = [], set()
    for col in df.columns:
        label = _column_label(str(col))
        label = label if label not in seen else str(col)   # never create two columns with the same name
        seen.add(label)
        labels.append(label)
    df.columns = labels
    return df


def table(rows, empty: str = "Nothing here yet.") -> None:
    if not rows:
        st.info(empty, icon=":material/inbox:")
        return
    st.dataframe(pretty_df(pd.DataFrame([dict(r) for r in rows])), hide_index=True)


def run_action(fn, success: str | None = None, rerun: bool = True):
    """Run a service call; show its error message instead of a stack trace."""
    try:
        result = fn()
    except Exception as e:  # services raise readable ValueError/PermissionError messages
        st.error(str(e))
        return None
    if success:
        st.session_state["flash"] = success
    if rerun:
        st.rerun()
    return result


def flash() -> None:
    msg = st.session_state.pop("flash", None)
    if msg:
        st.success(msg, icon=":material/check_circle:")
    warn = st.session_state.pop("flash_warning", None)
    if warn:
        st.warning(warn, icon=":material/warning:")


def report_auto_draft(result: dict | None, approved_text: str = "Approved.") -> None:
    """Flash the outcome of an approval followed by the automatic Gmail draft, then rerun."""
    if result is None:
        return
    if result["status"] == "created":
        st.session_state["flash"] = f"{approved_text} {result['message']}"
    elif result["status"] in ("skipped", "failed"):
        st.session_state["flash"] = approved_text
        st.session_state["flash_warning"] = (result["message"] + " Fix that, then press the button in "
                                             "Outreach → Outbox to try again.")
    else:
        st.session_state["flash"] = approved_text
    st.rerun()


def report_send(result: dict | None) -> None:
    """Flash the outcome of "Approve and send" or "Send now", then rerun."""
    if result is None:
        return
    if result["status"] == "sent":
        st.session_state["flash"] = result["message"]
    else:
        st.session_state["flash_warning"] = (result["message"] + " It is in Outreach → Outbox: send it again "
                                             "from there, or put it in Gmail Drafts.")
    st.rerun()


def report_many(result: dict | None, one: bool = False) -> None:
    """Flash the outcome of approving several messages (messages.approve_all / approve_drafts), then rerun.
    one=True: it was a single draft, so say it without counting."""
    if result is None:
        return
    sent, drafted, approved = len(result["sent"]), len(result["drafted"]), len(result["approved"])
    if one:
        done = ("Approved and sent." if sent else "Approved. It is in the seller's Gmail Drafts." if drafted
                else "Approved." if approved else None)
    else:
        parts = [f"{sent} sent" if sent else "", f"{drafted} placed in Gmail Drafts" if drafted else "",
                 f"{approved - sent - drafted} approved only" if approved > sent + drafted else ""]
        done = (", ".join(p for p in parts if p) or "0 approved") + "."
    if done:
        st.session_state["flash"] = done
    if result["skipped"]:
        tail = " An approved email that did not go is in Outreach → Outbox." if approved > sent + drafted else ""
        st.session_state["flash_warning"] = "Not done:\n\n" + "\n".join(
            f"- #{s['id']} {s['company']}: {s['reason']}" for s in result["skipped"]) + (f"\n\n{tail}" if tail else "")
    st.rerun()


def model(settings: Settings, tier: str = "main"):
    """tier "light" for research and classification, "main" for drafting."""
    from app import llm
    return llm.gemini_transport(settings, tier=tier) if settings.gemini_api_key else None


def mail_provider(settings: Settings, user_id: int):
    from app.mail import GmailProvider
    return GmailProvider(settings, user_id)


def users(conn) -> dict[int, str]:
    return {r["id"]: r["full_name"] for r in conn.execute("SELECT id, full_name FROM users WHERE is_active=1")}
