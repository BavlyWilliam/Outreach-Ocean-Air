"""The look-and-feel layer: readable tables, a complete grouped menu, and the Today buttons that open a page."""
import ast
from pathlib import Path

import pandas as pd

from app import auth, drafting
from tests.test_ui_smoke import APP, app_env  # noqa: F401  (pytest fixture)
from ui import theme
from ui.common import pretty_df


def _menu_labels() -> list[str]:
    """Page labels in ui/streamlit_app.PAGES, read from the source (importing it would run the app)."""
    tree = ast.parse(Path(APP).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "PAGES":
            return [page.elts[0].value for page in node.value.elts]
    raise AssertionError("PAGES not found")


def test_tables_show_readable_columns_short_times_and_dashes():
    df = pretty_df(pd.DataFrame([{"id": 1, "grp": "IT", "language_code": "it", "kind": "first_contact",
                                  "submitted_at": "2026-12-07T17:51:05Z", "approved_at": None,
                                  "email": "info@viajes.es", "started (UTC)": "x"}]))
    assert list(df.columns) == ["ID", "Group", "Language", "Kind", "Submitted at", "Approved at", "Email",
                                "Started (UTC)"]
    row = df.iloc[0]
    assert row["Kind"] == "first contact"
    assert row["Submitted at"] == "2026-12-07 17:51"
    assert row["Approved at"] == "—"
    assert row["Email"] == "info@viajes.es" and row["ID"] == 1


def test_audit_view_keeps_exact_codes_and_seconds():
    df = pretty_df(pd.DataFrame([{"action": "message_approved", "occurred_at": "2026-12-07T17:51:05Z"}]),
                   values=False)
    assert list(df.columns) == ["Action", "Occurred at"]
    assert df.iloc[0].tolist() == ["message_approved", "2026-12-07T17:51:05Z"]


def test_renaming_never_creates_two_columns_with_the_same_name():
    df = pretty_df(pd.DataFrame([{"language": "es", "language_code": "es"}]))
    assert len(set(df.columns)) == 2


def test_every_menu_page_has_a_group_and_an_icon():
    assert set(_menu_labels()) == set(theme.NAV)


def test_menu_groups_follow_the_role_and_today_shows_its_count():
    agent_menu = [label for label in _menu_labels() if label not in
                  ("Lead discovery", "Sales analytics", "Users and access", "Audit log")]
    css = theme.nav_rules(agent_menu, {"Today": 3})
    companies = agent_menu.index("Companies") + 1          # first Sales page this role sees
    assert f'div:nth-child({companies})::before {{ content: "SALES"' in css
    assert css.count('content: "SALES"') == 1
    assert 'div:nth-child(1) [data-testid="stRadioOption"] p::after { content: "3"' in css


def test_open_page_button_on_today_switches_the_menu(app_env):  # noqa: F811
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    s, c = app_env
    sid = auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!")
    owner = auth.current_user(c, s, sid)
    company = c.execute("SELECT id FROM companies").fetchone()[0]
    contact = c.execute("SELECT id FROM contacts WHERE company_id=?", (company,)).fetchone()[0]
    drafting.draft_outreach(c, s, owner, None, company_id=company, contact_id=contact)   # "not submitted yet"
    # The app caches its settings (and so its database path) once per process: start and end clean,
    # so this test and the smoke test each use their own database whatever order they run in.
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(APP, default_timeout=60)
        at.session_state["sid"] = sid
        at.run()
        assert not at.exception, at.exception
        assert at.sidebar.radio[0].value == "Today"
        at.button(key="go_unfinished").click().run()
        assert not at.exception, at.exception
        assert at.sidebar.radio[0].value == "Outreach"
    finally:
        st.cache_resource.clear()
