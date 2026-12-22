import pytest

from app import auth
from app.config import load_settings
from app.db import connect, migrate

OWNER_PW = "OwnerPassw0rd!"
AMIRA_PW = "AmiraPassw0rd!"


_APP_ENV_VARS = ("APP_ENV", "DATABASE_PATH", "TOKEN_PEPPER", "OUTBOUND_MODE", "TEST_EMAIL_ADDRESS",
                 "DAILY_EMAIL_LIMIT", "COMPANY_WEBSITE", "FOLLOWUP_BUSINESS_DAYS", "SESSION_TTL_MINUTES",
                 "AUTO_GMAIL_DRAFT_ON_APPROVE", "GMAIL_CLIENT_SECRETS", "GEMINI_API_KEY", "GEMINI_MODEL",
                 "GEMINI_LIGHT_MODEL", "GEMINI_FALLBACK_MODELS", "GEMINI_SEARCH_MODEL", "GEMINI_SEARCH_MODELS",
                 "GOOGLE_PLACES_API_KEY", "CATALOGUE_AI_IMPORT", "SEND_GAP_SECONDS",
                 "BANNER_COMPANY_NAME")


@pytest.fixture(autouse=True)
def _no_local_env(monkeypatch):
    """Tests never read the developer's .env: on the go-live laptop it says APP_ENV=prod,
    OUTBOUND_MODE=live and points DATABASE_PATH at the real database. Each test sets what it needs."""
    import os
    monkeypatch.setattr("app.config.load_dotenv", lambda *args, **kwargs: False)
    for name in list(os.environ):
        if name in _APP_ENV_VARS or name.startswith("DISCOVERY_"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _no_cached_app_database():
    """The app keeps its database setup in Streamlit's cache for the whole process: without this, a page
    test could open the database of the page test before it."""
    import streamlit as st
    from app import llm
    st.cache_resource.clear()
    llm._busy.clear()          # which Gemini models were overloaded a moment ago
    yield
    st.cache_resource.clear()


@pytest.fixture(autouse=True)
def _banner_copies_in_tmp(monkeypatch, tmp_path):
    """Banners labelled with a partner's name (app/banners.py) go to a temporary folder,
    never to the project's data/banners."""
    monkeypatch.setattr("app.banners.CACHE_DIR", tmp_path / "banners")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test may reach the internet: every provider in the tests is a fake."""
    import ipaddress
    import socket

    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_create_connection = socket.create_connection

    def is_loopback(address):
        host = address[0] if isinstance(address, tuple) else address
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def refuse(address, *args, **kwargs):
        if is_loopback(address):
            return
        raise RuntimeError("Tests must not use the network (a provider was not faked).")

    def guarded_connect(sock, address, *args, **kwargs):
        if is_loopback(address):
            return original_connect(sock, address, *args, **kwargs)
        return refuse(address)

    def guarded_connect_ex(sock, address, *args, **kwargs):
        if is_loopback(address):
            return original_connect_ex(sock, address, *args, **kwargs)
        return refuse(address)

    def guarded_create_connection(address, *args, **kwargs):
        if is_loopback(address):
            return original_create_connection(address, *args, **kwargs)
        return refuse(address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "create_connection", guarded_create_connection)
    # Email-domain checks use DNS (UDP), which the lines above do not cover.
    monkeypatch.setattr("app.leads.lookup_mx", lambda domain: "unknown")


@pytest.fixture
def settings(tmp_path):
    return load_settings(app_env="test", database_path=tmp_path / "t.sqlite3",
                         token_pepper="x" * 48)


@pytest.fixture
def conn(settings):
    c = connect(settings.database_path)
    migrate(c)
    yield c
    c.close()


@pytest.fixture
def owner(conn, settings):
    return auth.create_owner(conn, settings, email="owner@example.com",
                             full_name="Owner", password=OWNER_PW)


@pytest.fixture
def amira_id(conn, settings, owner):
    return auth.create_user(conn, settings, owner, email="amira@example.com",
                            full_name="Amira", role_code="sales_manager", password=AMIRA_PW)


@pytest.fixture
def amira(conn, settings, amira_id):
    sid = auth.login(conn, settings, email="amira@example.com", password=AMIRA_PW)
    return auth.current_user(conn, settings, sid)
