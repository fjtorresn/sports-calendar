"""Dependencies shared by the endpoints. Each one can be swapped in tests via ``dependency_overrides``."""

import logging
from collections.abc import Callable

from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import InvalidTokenError, decode_access_token
from app.models import User
from app.services.errors import AuthenticationError

logger = logging.getLogger(__name__)

# tokenUrl tells Swagger's Authorize button where to log in.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token")

SyncEnqueuer = Callable[[int], None]


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    """The user is whoever the access token says; never an id from the URL (see ADR 0006)."""
    try:
        user_id = decode_access_token(token)
    except InvalidTokenError:
        raise AuthenticationError("Invalid or expired token") from None
    user = db.get(User, user_id)
    # A deactivated user's access token stops working right away, not when it expires.
    if user is None or not user.is_active:
        raise AuthenticationError("Invalid or expired token")
    return user


def _enqueue_sync(competition_id: int) -> None:
    # Imported here so the API process only loads Celery when it actually enqueues.
    from app.workers.tasks import sync_competition_task

    try:
        sync_competition_task.delay(competition_id)
    except Exception:
        # The subscription is already saved; if the broker is down, the daily sync catches up.
        logger.exception("Could not enqueue a sync for competition %s", competition_id)


def get_sync_enqueuer() -> SyncEnqueuer:
    return _enqueue_sync
