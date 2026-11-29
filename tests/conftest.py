import pytest

from app import auth
from app.config import load_settings
from app.db import connect, migrate

OWNER_PW = "OwnerPassw0rd!"
AMIRA_PW = "AmiraPassw0rd!"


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
