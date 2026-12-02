import json

import pytest

from app import auth
from app.rbac import Perm, PermissionDenied

from .conftest import AMIRA_PW, OWNER_PW


def _login(conn, settings, email="amira@example.com", pw=AMIRA_PW):
    return auth.login(conn, settings, email=email, password=pw)


def _redeem(conn, settings, code, pw=AMIRA_PW, email="amira@example.com"):
    return auth.redeem_token(conn, settings, email=email, code=code, new_password=pw)


def test_owner_logs_in_with_email_and_password_only(conn, settings, owner):
    sid = _login(conn, settings, email="owner@example.com", pw=OWNER_PW)
    assert auth.current_user(conn, settings, sid).role_code == "owner"


def test_owner_never_receives_a_code(conn, settings, owner):
    with pytest.raises(PermissionDenied):
        auth.issue_token(conn, settings, owner, user_id=owner.id)


def test_new_user_cannot_log_in_before_activation(conn, settings, amira_invite):
    with pytest.raises(auth.AuthError):
        _login(conn, settings)


def test_activation_sets_password_then_normal_login(conn, settings, amira_invite):
    _, code = amira_invite
    assert code.purpose == "activation"
    assert auth.current_user(conn, settings, _redeem(conn, settings, code.plaintext))
    assert auth.current_user(conn, settings, _login(conn, settings)).email == "amira@example.com"


def test_code_works_only_once(conn, settings, amira_invite):
    code = amira_invite[1].plaintext
    _redeem(conn, settings, code)
    with pytest.raises(auth.AuthError):
        _redeem(conn, settings, code, pw="AnotherPassw0rd!")


def test_code_typed_in_lower_case_with_spaces_still_works(conn, settings, amira_invite):
    code = amira_invite[1].plaintext.lower().replace("-", " ")
    assert _redeem(conn, settings, code)


def test_code_is_short_and_readable(amira_invite):
    code = amira_invite[1].plaintext
    assert code.startswith("OA-") and len(code) == 27


def test_code_for_another_user_is_rejected(conn, settings, owner, amira_invite):
    _, bob_code = auth.create_user(conn, settings, owner, email="bob@example.com",
                                   full_name="Bob", role_code="viewer")
    with pytest.raises(auth.AuthError):
        _redeem(conn, settings, bob_code.plaintext)


def test_codes_are_stored_only_as_hash(conn, settings, amira_invite):
    code = amira_invite[1].plaintext
    dump = "\n".join(str(tuple(r)) for t in ("access_tokens", "audit_log")
                     for r in conn.execute(f"SELECT * FROM {t}"))
    assert code not in dump


def test_expired_code_is_rejected(conn, settings, amira_invite):
    tid, code = amira_invite[1].token_id, amira_invite[1].plaintext
    conn.execute("UPDATE access_tokens SET created_at='2020-01-01T00:00:00Z',"
                 " expires_at='2020-01-02T00:00:00Z' WHERE id=?", (tid,))
    with pytest.raises(auth.AuthError):
        _redeem(conn, settings, code)


def test_revoked_code_is_rejected(conn, settings, owner, amira_invite):
    auth.revoke_token(conn, settings, owner, amira_invite[1].token_id)
    with pytest.raises(auth.AuthError):
        _redeem(conn, settings, amira_invite[1].plaintext)


def test_new_code_replaces_older_unused_code(conn, settings, owner, amira_invite):
    uid, old = amira_invite
    new = auth.issue_token(conn, settings, owner, user_id=uid)
    with pytest.raises(auth.AuthError):
        _redeem(conn, settings, old.plaintext)
    assert _redeem(conn, settings, new.plaintext)


def test_password_reset_changes_password_and_ends_sessions(conn, settings, owner, amira, amira_id):
    sid = _login(conn, settings)
    reset = auth.issue_token(conn, settings, owner, user_id=amira_id)
    assert reset.purpose == "password_reset"
    _redeem(conn, settings, reset.plaintext, pw="BrandNewPassw0rd!")
    with pytest.raises(auth.AuthError):
        auth.current_user(conn, settings, sid)       # old session ended
    with pytest.raises(auth.AuthError):
        _login(conn, settings)                         # old password gone
    assert _login(conn, settings, pw="BrandNewPassw0rd!")


def test_amira_cannot_manage_access(conn, settings, amira, amira_id):
    with pytest.raises(PermissionDenied):
        auth.issue_token(conn, settings, amira, user_id=amira_id)
    with pytest.raises(PermissionDenied):
        auth.create_user(conn, settings, amira, email="x@example.com", full_name="X",
                         role_code="viewer")
    with pytest.raises(PermissionDenied):
        auth.change_role(conn, settings, amira, amira_id, "vp")
    with pytest.raises(PermissionDenied):
        auth.set_active(conn, settings, amira, amira_id, True)


def test_owner_role_cannot_be_assigned(conn, settings, owner, amira_id):
    with pytest.raises(PermissionDenied):
        auth.change_role(conn, settings, owner, amira_id, "owner")
    with pytest.raises(PermissionDenied):
        auth.create_user(conn, settings, owner, email="y@example.com", full_name="Y",
                         role_code="owner")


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


def test_wrong_codes_also_count_towards_lockout(conn, settings, amira_invite):
    for _ in range(auth.MAX_FAILED_LOGINS):
        with pytest.raises(auth.AuthError):
            _redeem(conn, settings, "OA-AAAA-AAAA-AAAA-AAAA-AAAA")
    with pytest.raises(auth.AuthError):  # right code, but locked
        _redeem(conn, settings, amira_invite[1].plaintext)


def test_owner_password_reset_from_command_line(conn, settings, owner):
    auth.owner_reset_password(conn, settings, email="owner@example.com",
                              new_password="FreshOwnerPassw0rd!")
    assert _login(conn, settings, email="owner@example.com", pw="FreshOwnerPassw0rd!")


def test_actions_are_audited_without_secrets(conn, settings, amira, amira_invite):
    with pytest.raises(auth.AuthError):
        _login(conn, settings, pw="WrongPassw0rd!")
    _login(conn, settings)
    actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    for a in ["user.owner_created", "user.created", "token.issued", "auth.activation",
              "auth.login_failed", "auth.login"]:
        assert a in actions
    blob = json.dumps([dict(r) for r in conn.execute("SELECT * FROM audit_log")])
    assert AMIRA_PW not in blob and OWNER_PW not in blob
    assert amira_invite[1].plaintext not in blob


def test_owner_bootstrap_only_once(conn, settings, owner):
    with pytest.raises(PermissionDenied):
        auth.create_owner(conn, settings, email="other@example.com", full_name="O",
                          password="GoodPassw0rd!")
