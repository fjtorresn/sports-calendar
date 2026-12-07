from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core import security
from app.core.config import get_settings


def test_password_hash_verifies_only_the_right_password() -> None:
    hashed = security.hash_password("correct horse battery")

    assert hashed.startswith("$argon2id$")
    assert security.verify_password("correct horse battery", hashed) == (True, None)
    assert security.verify_password("wrong horse battery", hashed)[0] is False


def test_outdated_hash_parameters_ask_for_a_rehash() -> None:
    from pwdlib import PasswordHash
    from pwdlib.hashers.argon2 import Argon2Hasher

    weak = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=8192),)).hash("correct horse battery")

    valid, new_hash = security.verify_password("correct horse battery", weak)

    assert valid
    assert new_hash is not None and new_hash != weak


def test_missing_hash_never_verifies() -> None:
    assert security.verify_password("anything at all", None) == (False, None)


def test_access_token_round_trip() -> None:
    assert security.decode_access_token(security.create_access_token(42)) == 42


def test_expired_access_token_is_rejected() -> None:
    token = security.create_access_token(42, now=datetime.now(UTC) - timedelta(hours=1))

    with pytest.raises(security.InvalidTokenError):
        security.decode_access_token(token)


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param({"type": "refresh"}, id="wrong type"),
        pytest.param({"sub": "admin"}, id="non-numeric subject"),
    ],
)
def test_tokens_with_unexpected_claims_are_rejected(claims: dict) -> None:
    now = datetime.now(UTC)
    payload = {"sub": "42", "type": "access", "iat": now, "exp": now + timedelta(minutes=5)} | claims
    token = jwt.encode(payload, get_settings().jwt_secret.get_secret_value(), algorithm=security.ALGORITHM)

    with pytest.raises(security.InvalidTokenError):
        security.decode_access_token(token)


def test_token_signed_with_another_key_is_rejected() -> None:
    now = datetime.now(UTC)
    payload = {"sub": "42", "type": "access", "iat": now, "exp": now + timedelta(minutes=5)}
    forged = jwt.encode(payload, "a-different-secret-that-is-long-enough", algorithm=security.ALGORITHM)

    with pytest.raises(security.InvalidTokenError):
        security.decode_access_token(forged)


def test_unsigned_token_is_rejected() -> None:
    """The classic JWT attack: ``alg: none`` with no signature at all."""
    now = datetime.now(UTC)
    payload = {"sub": "42", "type": "access", "iat": now, "exp": now + timedelta(minutes=5)}
    unsigned = jwt.encode(payload, None, algorithm="none")

    with pytest.raises(security.InvalidTokenError):
        security.decode_access_token(unsigned)


def test_refresh_tokens_are_random_and_hashed_deterministically() -> None:
    first, second = security.generate_refresh_token(), security.generate_refresh_token()

    assert first != second
    assert security.hash_token(first) == security.hash_token(first)
    assert security.hash_token(first) != first
