import sqlite3

import pytest

from app.config import ConfigError, load_settings
from app.db import migrate


def test_weak_pepper_is_refused(tmp_path):
    with pytest.raises(ConfigError):
        load_settings(app_env="test", database_path=tmp_path / "x.db", token_pepper="short")


def test_each_environment_gets_its_own_database(monkeypatch):
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    dev = load_settings(app_env="dev", token_pepper="p" * 40)
    prod = load_settings(app_env="prod", token_pepper="p" * 40)
    assert dev.database_path != prod.database_path


def test_migrations_are_idempotent(conn):
    assert migrate(conn) == []  # second run applies nothing


def test_seed_data(conn):
    assert {r[0] for r in conn.execute("SELECT code FROM languages")} == {"en", "es", "it", "ar", "pt"}
    assert {r[0] for r in conn.execute("SELECT code FROM markets")} == {"ES_LATAM", "IT", "UAE", "BR"}
    assert conn.execute("SELECT market_code FROM countries WHERE iso2='BR'").fetchone()[0] == "BR"
    assert conn.execute("SELECT user_id FROM language_owners WHERE language_code='pt'").fetchone()[0] is None


def test_audit_log_is_append_only(conn, owner):
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM audit_log")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE audit_log SET action='x'")


def test_only_one_owner_can_exist(conn):
    conn.execute("INSERT INTO users (email, full_name, role_code, password_hash, created_at,"
                 " updated_at) VALUES ('a@x.com','A','owner','h','t','t')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO users (email, full_name, role_code, password_hash, created_at,"
                     " updated_at) VALUES ('b@x.com','B','owner','h','t','t')")


def test_company_country_and_language_are_independent(conn):
    # An Italian-speaking company based in the UAE is valid.
    conn.execute("INSERT INTO companies (name, domain, country_iso2, market_code,"
                 " preferred_language, language_source, created_at, updated_at)"
                 " VALUES ('X','x.ae','AE','UAE','it','manual','t','t')")
    row = conn.execute("SELECT country_iso2, preferred_language FROM companies").fetchone()
    assert tuple(row) == ("AE", "it")


def test_suppression_is_unique_case_insensitive(conn):
    conn.execute("INSERT INTO suppression (kind, value, reason, created_at)"
                 " VALUES ('email','Info@X.com','opt_out','t')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO suppression (kind, value, reason, created_at)"
                     " VALUES ('email','info@x.com','opt_out','t')")


def test_upgrade_from_phase_1_database_keeps_owner_login(tmp_path, settings):
    """Bavly's existing database (only 001 applied) upgrades cleanly."""
    from app import auth, security
    from app.db import MIGRATIONS_DIR, connect, utcnow

    c = connect(tmp_path / "old.sqlite3")
    c.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    c.executescript("BEGIN;" + (MIGRATIONS_DIR / "001_foundations.sql").read_text()
                    + "\nINSERT INTO schema_migrations VALUES ('001_foundations.sql','t'); COMMIT;")
    now = utcnow()
    c.execute("INSERT INTO users (email, full_name, role_code, password_hash, created_at, updated_at)"
              " VALUES ('o@x.com','O','owner',?,?,?)",
              (security.hash_password("OwnerPassw0rd!"), now, now))
    c.execute("INSERT INTO access_tokens (user_id, token_hash, token_prefix, scopes_json,"
              " created_at, created_by, expires_at) VALUES (1,'h','oat_x','[]',?,1,'2099-01-01T00:00:00Z')",
              (now,))
    assert migrate(c)[0] == "002_invitation_login.sql"
    assert c.execute("SELECT used_at FROM access_tokens").fetchone()[0] is not None
    assert auth.login(c, settings, email="o@x.com", password="OwnerPassw0rd!")
