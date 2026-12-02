"""Small helpers shared by the Streamlit pages."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from app.config import Settings

LANG_NAMES = {"es": "Spanish", "it": "Italian", "en": "English", "ar": "Arabic"}
MARKETS = {"ES_LATAM": "Spanish-speaking", "IT": "Italy", "UAE": "UAE"}


def table(rows, empty: str = "Nothing here yet.") -> None:
    if not rows:
        st.info(empty)
        return
    st.dataframe(pd.DataFrame([dict(r) for r in rows]), hide_index=True)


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
        st.success(msg)


def model(settings: Settings, tier: str = "main"):
    """tier "light" for research and classification, "main" for drafting."""
    from app import llm
    return llm.gemini_transport(settings, tier=tier) if settings.gemini_api_key else None


def mail_provider(settings: Settings, user_id: int):
    from app.mail import GmailProvider
    return GmailProvider(settings, user_id)


def users(conn) -> dict[int, str]:
    return {r["id"]: r["full_name"] for r in conn.execute("SELECT id, full_name FROM users WHERE is_active=1")}
