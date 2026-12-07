"""Password hashing and token primitives (ADR 0006). No database access here."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt
from pwdlib import PasswordHash

from app.core.config import get_settings

ALGORITHM = "HS256"
ACCESS_TOKEN_TYPE = "access"

# Argon2id with pwdlib's current recommended parameters.
_password_hash = PasswordHash.recommended()


class InvalidTokenError(Exception):
    """The access token is missing, malformed, expired, forged or of the wrong type."""


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, hashed: str | None) -> tuple[bool, str | None]:
    """Return (valid, new_hash). ``new_hash`` is set when the stored hash uses outdated parameters.

    With no stored hash (unknown user, or a CLI user without a password) a dummy hash is
    still verified, so the response takes as long as a real check and timing doesn't
    reveal which emails are registered.
    """
    if hashed is None:
        _password_hash.verify(password, _dummy_hash())
        return False, None
    return _password_hash.verify_and_update(password, hashed)


@lru_cache
def _dummy_hash() -> str:
    return _password_hash.hash(secrets.token_urlsafe(16))


def create_access_token(user_id: int, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    settings = get_settings()
    claims = {
        "sub": str(user_id),
        "type": ACCESS_TOKEN_TYPE,
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=ALGORITHM)


def decode_access_token(token: str) -> int:
    """Return the user id in a valid access token."""
    try:
        claims = jwt.decode(
            token,
            get_settings().jwt_secret.get_secret_value(),
            # Pinning the algorithm blocks "alg: none" and algorithm-confusion attacks.
            algorithms=[ALGORITHM],
            options={"require": ["exp", "iat", "sub", "type"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError from exc
    if claims["type"] != ACCESS_TOKEN_TYPE or not claims["sub"].isdigit():
        raise InvalidTokenError
    return int(claims["sub"])


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """SHA-256, not Argon2: a 256-bit random token can't be brute-forced, so a slow hash adds nothing."""
    return hashlib.sha256(token.encode()).hexdigest()
