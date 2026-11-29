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


def test_tokens_are_unique_and_long():
    toks = {security.new_token() for _ in range(1000)}
    assert len(toks) == 1000
    assert all(t.startswith("OA-") and len(t) == 27 for t in toks)


def test_keyed_hash_depends_on_pepper():
    assert security.keyed_hash("t", "a" * 32) != security.keyed_hash("t", "b" * 32)
