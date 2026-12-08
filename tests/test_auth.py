import json

import pytest

from app import auth
from app.rbac import Perm, PermissionDenied

from .conftest import AMIRA_PW, OWNER_PW


def _login(conn, settings, email="amira@example.com", pw=AMIRA_PW):
    return auth.login(conn, settings, email=email, password=pw)


def test_owner_logs_in_with_email_and_password_only(conn, settings, owner):
    sid = _login(conn, settings, email="owner@example.com", pw=OWNER_PW)
    assert auth.current_user(conn, settings, sid).role_code == "owner"


def test_owner_creates_a_user_who_logs_in_with_email_and_password(conn, settings, amira_id):
    me = auth.current_user(conn, settings, _login(conn, settings))
    assert me.id == amira_id and me.role_code == "sales_manager"


def test_email_is_the_username_in_any_letter_case(conn, settings, amira_id):
    assert _login(conn, settings, email="  Amira@Example.com ")


def test_new_user_needs_a_strong_password(conn, settings, owner):
    with pytest.raises(ValueError):
        auth.create_user(conn, settings, owner, email="weak@example.com", full_name="Weak",
                         role_code="viewer", password="password")
    assert not conn.execute("SELECT 1 FROM users WHERE email='weak@example.com'").fetchone()


def test_the_same_email_cannot_be_added_twice(conn, settings, owner, amira_id):
    with pytest.raises(ValueError, match="already exists"):
        auth.create_user(conn, settings, owner, email="AMIRA@example.com", full_name="Amira Two",
                         role_code="viewer", password="AnotherPassw0rd!")


def test_job_title_is_saved_for_the_signature(conn, settings, owner):
    uid = auth.create_user(conn, settings, owner, email="it@example.com", full_name="Italian Seller",
                           role_code="sales_agent", password="ItalianSell3r!", job_title="Partner Manager")
    assert conn.execute("SELECT job_title FROM users WHERE id=?", (uid,)).fetchone()[0] == "Partner Manager"


def test_passwords_are_stored_only_as_hash(conn, settings, amira_id):
    dump = "\n".join(str(tuple(r)) for t in ("users", "audit_log") for r in conn.execute(f"SELECT * FROM {t}"))
    assert AMIRA_PW not in dump and OWNER_PW not in dump
    assert conn.execute("SELECT password_hash FROM users WHERE id=?", (amira_id,)).fetchone()[0].startswith("scrypt$")


def test_owner_sets_a_new_password_old_one_and_sessions_end(conn, settings, owner, amira, amira_id):
    sid = _login(conn, settings)
    auth.set_password(conn, settings, owner, amira_id, "BrandNewPassw0rd!")
    with pytest.raises(auth.AuthError):
        auth.current_user(conn, settings, sid)       # old session ended
    with pytest.raises(auth.AuthError):
        _login(conn, settings)                         # old password gone
    assert _login(conn, settings, pw="BrandNewPassw0rd!")


def test_setting_a_password_clears_a_lockout(conn, settings, owner, amira, amira_id):
    for _ in range(auth.MAX_FAILED_LOGINS):
        with pytest.raises(auth.AuthError):
            _login(conn, settings, pw="WrongPassw0rd!")
    auth.set_password(conn, settings, owner, amira_id, "BrandNewPassw0rd!")
    assert _login(conn, settings, pw="BrandNewPassw0rd!")


def test_new_password_must_be_strong(conn, settings, owner, amira_id):
    with pytest.raises(ValueError):
        auth.set_password(conn, settings, owner, amira_id, "short")
    assert _login(conn, settings)                      # unchanged


def test_owner_changes_own_password_only_from_the_command_line(conn, settings, owner):
    with pytest.raises(PermissionDenied):
        auth.set_password(conn, settings, owner, owner.id, "FreshOwnerPassw0rd!")


def test_account_without_a_password_cannot_log_in_until_one_is_set(conn, settings, owner):
    """Users created with an invitation code before 2026-12-08 that never used it."""
    conn.execute("INSERT INTO users (email, full_name, role_code, password_hash, created_at, updated_at)"
                 " VALUES ('old@example.com','Old','viewer',?,'t','t')", (auth.UNUSABLE_PASSWORD,))
    with pytest.raises(auth.AuthError):
        _login(conn, settings, email="old@example.com", pw=auth.UNUSABLE_PASSWORD)
    uid = conn.execute("SELECT id FROM users WHERE email='old@example.com'").fetchone()[0]
    auth.set_password(conn, settings, owner, uid, "NowItWorks123")
    assert _login(conn, settings, email="old@example.com", pw="NowItWorks123")


def test_amira_cannot_manage_access(conn, settings, amira, amira_id):
    with pytest.raises(PermissionDenied):
        auth.set_password(conn, settings, amira, amira_id, "HerOwnPassw0rd!")
    with pytest.raises(PermissionDenied):
        auth.create_user(conn, settings, amira, email="x@example.com", full_name="X",
                         role_code="viewer", password="SomePassw0rd!")
    with pytest.raises(PermissionDenied):
        auth.change_role(conn, settings, amira, amira_id, "vp")
    with pytest.raises(PermissionDenied):
        auth.set_active(conn, settings, amira, amira_id, True)


def test_owner_role_cannot_be_assigned(conn, settings, owner, amira_id):
    with pytest.raises(PermissionDenied):
        auth.change_role(conn, settings, owner, amira_id, "owner")
    with pytest.raises(PermissionDenied):
        auth.create_user(conn, settings, owner, email="y@example.com", full_name="Y",
                         role_code="owner", password="SomePassw0rd!")


def test_owner_cannot_change_own_role(conn, settings, owner):
    with pytest.raises(PermissionDenied):
        auth.change_role(conn, settings, owner, owner.id, "viewer")


def test_deactivation_removes_access_immediately(conn, settings, owner, amira, amira_id):
    sid = _login(conn, settings)
    auth.set_active(conn, settings, owner, amira_id, False)
    with pytest.raises(auth.AuthError):
        auth.current_user(conn, settings, sid)
    with pytest.raises(auth.AuthError):
        _login(conn, settings)


def test_amira_role_permissions(amira, owner):
    # Owner decision 2026-12-01: Amira approves only her own-language first contacts
    # (rules in app/approvals.py) and is the Operational Manager for discounts <= 15%.
    assert not amira.can(Perm.MESSAGES_APPROVE)
    assert amira.can(Perm.MESSAGES_APPROVE_FIRST_CONTACT)
    assert amira.can(Perm.DISCOUNT_APPROVE_STANDARD)
    assert not owner.can(Perm.DISCOUNT_APPROVE_STANDARD)  # technical owner, no discount authority
    assert not owner.can(Perm.DISCOUNT_APPROVE_HIGH)
    assert not amira.can(Perm.DISCOUNT_APPROVE_HIGH)
    assert not amira.can(Perm.USERS_MANAGE)


def test_lockout_after_repeated_failures(conn, settings, amira):
    for _ in range(auth.MAX_FAILED_LOGINS):
        with pytest.raises(auth.AuthError):
            _login(conn, settings, pw="WrongPassw0rd!")
    with pytest.raises(auth.AuthError):  # correct password, but locked
        _login(conn, settings)


def test_owner_password_reset_from_command_line(conn, settings, owner):
    auth.owner_reset_password(conn, settings, email="owner@example.com",
                              new_password="FreshOwnerPassw0rd!")
    assert _login(conn, settings, email="owner@example.com", pw="FreshOwnerPassw0rd!")


def test_actions_are_audited_without_secrets(conn, settings, owner, amira, amira_id):
    with pytest.raises(auth.AuthError):
        _login(conn, settings, pw="WrongPassw0rd!")
    _login(conn, settings)
    auth.set_password(conn, settings, owner, amira_id, "BrandNewPassw0rd!")
    actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    for a in ["user.owner_created", "user.created", "auth.login_failed", "auth.login", "user.password_set"]:
        assert a in actions
    blob = json.dumps([dict(r) for r in conn.execute("SELECT * FROM audit_log")])
    assert AMIRA_PW not in blob and OWNER_PW not in blob and "BrandNewPassw0rd!" not in blob


def test_owner_bootstrap_only_once(conn, settings, owner):
    with pytest.raises(PermissionDenied):
        auth.create_owner(conn, settings, email="other@example.com", full_name="O",
                          password="GoodPassw0rd!")
