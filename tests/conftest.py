import pytest

from app import auth
from app.config import load_settings
from app.db import connect, migrate

OWNER_PW = "OwnerPassw0rd!"
AMIRA_PW = "AmiraPassw0rd!"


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
def amira_invite(conn, settings, owner):
    return auth.create_user(conn, settings, owner, email="amira@example.com",
                            full_name="Amira", role_code="sales_manager")


@pytest.fixture
def amira_id(amira_invite):
    return amira_invite[0]


@pytest.fixture
def amira(conn, settings, amira_invite):
    sid = auth.redeem_token(conn, settings, email="amira@example.com",
                            code=amira_invite[1].plaintext, new_password=AMIRA_PW)
    return auth.current_user(conn, settings, sid)
