"""Password hashing, token generation and token hashing.

* Passwords: scrypt (memory-hard, in Python's standard library) with a random
  salt per user. Slow on purpose, so stolen hashes are expensive to crack.
* Invitation codes (100 bits) and session ids (256 bits) come from the OS
  random generator. Because they are already high-entropy, a keyed hash (HMAC-SHA256 with a
  server-side secret, the "pepper") is enough: a stolen database alone
  cannot be used to check guesses, and lookups stay fast and indexable.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1
TOKEN_PREFIX = "OA"  # makes leaked tokens easy to spot in logs or secret scanners
_TOKEN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I confusion
MIN_PASSWORD_LENGTH = 12


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    return "scrypt${}${}${}${}${}".format(
        _SCRYPT_N, _SCRYPT_R, _SCRYPT_P,
        base64.b64encode(salt).decode(), base64.b64encode(dk).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt_b64),
            n=int(n), r=int(r), p=int(p),
        )
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


def check_password_strength(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if password.lower() == password or password.upper() == password or not any(c.isdigit() for c in password):
        raise ValueError("Password must mix upper case, lower case and digits.")


def new_token() -> str:
    """A one-time invitation code such as OA-7KQ2-M9XD-4RTW-PZ3H-8NCV.

    100 bits of randomness: far beyond guessing, especially as each code
    works once, expires, and failed attempts lock the account.
    """
    groups = ["".join(secrets.choice(_TOKEN_ALPHABET) for _ in range(4)) for _ in range(5)]
    return "-".join([TOKEN_PREFIX, *groups])


def normalise_token(value: str) -> str:
    """Accept codes typed in lower case or with spaces instead of dashes."""
    return "-".join(value.strip().upper().replace(" ", "-").split("-")).replace("--", "-")


def new_session_id() -> str:
    return secrets.token_urlsafe(32)


def keyed_hash(value: str, pepper: str) -> str:
    return hmac.new(pepper.encode(), value.encode(), hashlib.sha256).hexdigest()


def new_secret() -> str:
    """A fresh pepper for .env."""
    return secrets.token_urlsafe(48)
