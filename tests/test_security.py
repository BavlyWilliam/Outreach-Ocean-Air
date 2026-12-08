import pytest

from app import security


def test_password_hash_roundtrip():
    h = security.hash_password("GoodPassw0rd!")
    assert "GoodPassw0rd" not in h
    assert security.verify_password("GoodPassw0rd!", h)
    assert not security.verify_password("wrong", h)


def test_same_password_gives_different_hashes():
    assert security.hash_password("GoodPassw0rd!") != security.hash_password("GoodPassw0rd!")


@pytest.mark.parametrize("pw", ["short1A", "alllowercase123", "ALLUPPERCASE123", "NoDigitsHereAtAll"])
def test_weak_passwords_rejected(pw):
    with pytest.raises(ValueError):
        security.check_password_strength(pw)


def test_session_ids_are_unique_and_long():
    ids = {security.new_session_id() for _ in range(1000)}
    assert len(ids) == 1000
    assert all(len(i) >= 43 for i in ids)       # 256 bits, URL-safe base64


def test_keyed_hash_depends_on_pepper():
    assert security.keyed_hash("t", "a" * 32) != security.keyed_hash("t", "b" * 32)
