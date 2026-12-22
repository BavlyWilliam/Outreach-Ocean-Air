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
    auth.create_user(c, s, owner, email="amira@example.com", full_name="Amira", role_code="sales_manager",
                     password="AmiraPassw0rd!")
    auth.create_user(c, s, owner, email="seller.it@example.com", full_name="Italian Seller",
                     role_code="sales_agent", password="ItalianSell3r!")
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


def test_overture_maps_search_from_the_screen(app_env, monkeypatch):
    """Lead discovery, first tab: the country's language is used, and the candidates show below."""
    from streamlit.testing.v1 import AppTest

    from app import overture
    s, c = app_env
    asked = []

    def client():
        def query(box, categories):
            asked.append(categories)
            return "2026-12-16.0", [{"id": "a1", "confidence": 0.9, "websites": ["http://www.viaggiegitto.it/"],
                                     "emails": ["info@viaggiegitto.it"], "phones": ["+39061234"],
                                     "addresses": [{"locality": "Roma", "country": "IT"}],
                                     "names": {"primary": "Viaggi Egitto"}, "operating_status": "open",
                                     "taxonomy": {"primary": "travel_agent"}, "bbox": {"xmin": 12.49, "ymin": 41.89}}]
        return query
    monkeypatch.setattr(overture, "overture_client", client)
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["sid"] = auth.login(c, s, email="amira@example.com", password="AmiraPassw0rd!")
    at.run()
    at.sidebar.radio[0].set_value("Lead discovery").run()
    assert at.tabs[0].label == "Overture Maps (free)"
    at.text_input(key="v_loc").set_value("Roma")
    at.selectbox(key="v_cc").set_value("IT")
    next(b for b in at.button if b.label == "Search Overture Maps").click().run()
    assert not at.exception and not at.error, (at.exception, at.error)
    assert asked == [("travel_agent", "travel_service")]
    row = c.execute("SELECT name, website, preferred_language, lead_source FROM companies ORDER BY id DESC").fetchone()
    assert tuple(row) == ("Viaggi Egitto", "https://www.viaggiegitto.it", "it", "overture")
    assert any("Viaggi Egitto" in d.value.to_string() for d in at.dataframe)
