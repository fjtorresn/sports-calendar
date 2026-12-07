"""Login sessions: credentials in, token pairs out (ADR 0006).

Callers own the commit, except where noted: revoking a family on token reuse must be
committed even though the request then fails.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.core.cache import Cache
from app.core.config import get_settings
from app.core.security import create_access_token, generate_refresh_token, hash_token, verify_password
from app.models import RefreshToken, User
from app.services.errors import AuthenticationError, RateLimitedError

MAX_FAILED_LOGINS = 5
FAILED_LOGIN_WINDOW_SECONDS = 15 * 60
# Revoked and expired tokens are kept a little longer than needed, for debugging.
PURGE_GRACE = timedelta(days=7)


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str


def _failed_logins_key(email: str, client_ip: str) -> str:
    return f"login-failures:{email.lower()}:{client_ip}"


def authenticate(db: Session, cache: Cache, email: str, password: str, client_ip: str) -> User:
    """Check the credentials, limiting failed attempts per email and IP (NFR-7).

    Unknown email, wrong password, password not set and inactive user all raise the same
    error, so the response doesn't reveal which emails are registered.
    """
    key = _failed_logins_key(email, client_ip)
    attempts = cache.get(key)
    if attempts is not None and int(attempts) >= MAX_FAILED_LOGINS:
        raise RateLimitedError("Too many failed logins; try again later")

    user = db.scalar(select(User).where(User.email == email.lower()))
    valid, new_hash = verify_password(password, user.hashed_password if user else None)
    if not (valid and user.is_active):
        cache.incr(key, FAILED_LOGIN_WINDOW_SECONDS)
        raise AuthenticationError("Incorrect email or password")

    cache.delete(key)
    if new_hash:
        # The stored hash used older Argon2 parameters; upgrade it while we have the password.
        user.hashed_password = new_hash
    return user


def issue_tokens(
    db: Session, user: User, family_id: uuid.UUID | None = None, now: datetime | None = None
) -> TokenPair:
    """A new access token plus a refresh token, starting a new session unless ``family_id`` is given."""
    now = now or datetime.now(UTC)
    refresh_token = generate_refresh_token()
    db.add(
        RefreshToken(
            user_id=user.id,
            family_id=family_id or uuid.uuid4(),
            token_hash=hash_token(refresh_token),
            expires_at=now + timedelta(days=get_settings().refresh_token_days),
        )
    )
    db.flush()
    return TokenPair(access_token=create_access_token(user.id, now), refresh_token=refresh_token)


def refresh(db: Session, refresh_token: str, now: datetime | None = None) -> TokenPair:
    """Exchange a refresh token for a new pair; the old one can't be used again (rotation)."""
    now = now or datetime.now(UTC)
    # FOR UPDATE: two concurrent refreshes with the same token are serialized, so only
    # one can win; the other then sees it as used.
    token = db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(refresh_token)).with_for_update()
    )
    if token is None or token.revoked_at is not None or token.expires_at <= now:
        raise AuthenticationError("Invalid refresh token")
    if token.used_at is not None:
        # A rotated token came back: someone has a copy. Either the user or the thief is
        # holding the newest token, and we can't tell which, so end the whole session.
        revoke_family(db, token.family_id, now)
        raise AuthenticationError("Invalid refresh token")

    user = db.get(User, token.user_id)
    if not user.is_active:
        raise AuthenticationError("Invalid refresh token")
    token.used_at = now
    return issue_tokens(db, user, token.family_id, now)


def logout(db: Session, refresh_token: str, now: datetime | None = None) -> None:
    """End the session the token belongs to. Unknown tokens are ignored: logout always succeeds."""
    family_id = db.scalar(select(RefreshToken.family_id).where(RefreshToken.token_hash == hash_token(refresh_token)))
    if family_id is not None:
        revoke_family(db, family_id, now)


def revoke_family(db: Session, family_id: uuid.UUID, now: datetime | None = None) -> None:
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now or datetime.now(UTC))
    )


def purge_refresh_tokens(db: Session, now: datetime | None = None) -> int:
    """Delete tokens that can no longer be used, so the table doesn't grow forever.

    Used-but-unexpired tokens stay: they are what detects reuse.
    """
    cutoff = (now or datetime.now(UTC)) - PURGE_GRACE
    result = db.execute(
        delete(RefreshToken).where(or_(RefreshToken.expires_at < cutoff, RefreshToken.revoked_at < cutoff))
    )
    return result.rowcount
