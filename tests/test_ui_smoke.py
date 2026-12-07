"""Every page of the Streamlit app renders for the owner, Amira and an Italian sales agent without errors."""
from pathlib import Path

import pytest

from app import assets as assets_mod, auth, catalogue, leads
from app.config import get_settings, load_settings
from app.db import connect, migrate
from app.leads import CompanyIn, ContactIn

APP = str(Path(__file__).resolve().parent.parent / "ui" / "streamlit_app.py")


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    db = tmp_path / "ui.sqlite3"
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_PATH", str(db))
    monkeypatch.setenv("TOKEN_PEPPER", "p" * 48)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    get_settings.cache_clear()
    s = load_settings()
    c = connect(db)
    migrate(c)
    owner = auth.create_owner(c, s, email="owner@example.com", full_name="Owner", password="OwnerPassw0rd!")
    _, tok = auth.create_user(c, s, owner, email="amira@example.com", full_name="Amira", role_code="sales_manager")
    auth.redeem_token(c, s, email="amira@example.com", code=tok.plaintext, new_password="AmiraPassw0rd!")
    _, tok = auth.create_user(c, s, owner, email="seller.it@example.com", full_name="Italian Seller",
                              role_code="sales_agent")
    auth.redeem_token(c, s, email="seller.it@example.com", code=tok.plaintext, new_password="ItalianSell3r!")
    cid, _ = leads.create_company(c, s, owner, CompanyIn(name="Viajes Sol", website="https://viajessol.es",
                                                         country_iso2="ES", preferred_language="es"))
    leads.add_contact(c, s, owner, cid, ContactIn(email="info@viajessol.es"))
    assets_mod.register_from_manifest(c, s, owner)
    yield s, c
    c.close()
    get_settings.cache_clear()


def _pages_for(s, c, email, password):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["sid"] = auth.login(c, s, email=email, password=password)
    at.run()
    assert not at.exception, at.exception
    labels = at.sidebar.radio[0].options
    for label in labels:
        at.sidebar.radio[0].set_value(label).run()
        assert not at.exception, f"{label}: {at.exception}"
    return labels


def test_every_page_renders_for_owner_and_amira(app_env):
    s, c = app_env
    owner_pages = _pages_for(s, c, "owner@example.com", "OwnerPassw0rd!")
    amira_pages = _pages_for(s, c, "amira@example.com", "AmiraPassw0rd!")
    assert "Users and access" in owner_pages and "Users and access" not in amira_pages
    assert {"Lead discovery", "Companies", "Outreach", "Deals and quotations"} <= set(amira_pages)
    assert owner_pages[0] == "Today"
    # With all outreach stopped, every page still renders, for a sales agent too.
    from app import outreach_control
    outreach_control.stop(c, s, auth.current_user(c, s, auth.login(c, s, email="owner@example.com",
                                                                   password="OwnerPassw0rd!")), "Smoke test")
    agent_pages = _pages_for(s, c, "seller.it@example.com", "ItalianSell3r!")
    assert "Today" in agent_pages and "Users and access" not in agent_pages
    _pages_for(s, c, "owner@example.com", "OwnerPassw0rd!")
