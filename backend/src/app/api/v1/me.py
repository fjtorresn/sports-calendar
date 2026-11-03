"""The authenticated user's own resources. There's no user id in these paths: the token decides whose they are."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.calendar import cache_key
from app.api.deps import SyncEnqueuer, get_current_user, get_sync_enqueuer
from app.core.cache import Cache, get_cache
from app.core.database import get_db
from app.ingestion.runner import followed_competition_ids, stale_competition_ids
from app.models import Event, Subscription, User
from app.schemas.event import EventResponse
from app.schemas.user import IcalResponse, SubscriptionCreate, SubscriptionResponse, UserResponse, UserUpdate
from app.services import subscriptions as svc
from app.services.calendar import get_calendar_events
from app.services.errors import InvalidInputError

router = APIRouter()

DEFAULT_CALENDAR_WINDOW = timedelta(days=30)
MAX_CALENDAR_WINDOW = timedelta(days=366)


@router.get("", response_model=UserResponse)
def read_me(user: User = Depends(get_current_user)) -> User:
    return user


@router.patch("", response_model=UserResponse)
def update_me(body: UserUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
    if body.timezone is not None:
        user.timezone = svc.validate_timezone(body.timezone)
    db.commit()
    return user


@router.get("/ical", response_model=IcalResponse)
def read_ical_url(user: User = Depends(get_current_user)) -> IcalResponse:
    return IcalResponse(url=svc.ical_url(user))


@router.post("/ical/rotate", response_model=IcalResponse)
def rotate_ical_url(
    user: User = Depends(get_current_user), db: Session = Depends(get_db), cache: Cache = Depends(get_cache)
) -> IcalResponse:
    """The old URL stops working immediately; re-subscribe your calendar app with the new one."""
    old_token = user.ical_token
    url = svc.rotate_ical_token(db, user)
    db.commit()
    cache.delete(cache_key(old_token))
    return IcalResponse(url=url)


@router.get("/subscriptions", response_model=list[SubscriptionResponse])
def list_subscriptions(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> list[Subscription]:
    return svc.list_subscriptions(db, user)


@router.post("/subscriptions", response_model=SubscriptionResponse, status_code=status.HTTP_201_CREATED)
def create_subscription(
    body: SubscriptionCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    cache: Cache = Depends(get_cache),
    enqueue_sync: SyncEnqueuer = Depends(get_sync_enqueuer),
) -> Subscription:
    subscription = svc.create_subscription(db, user, **body.model_dump())
    stale = stale_competition_ids(db, followed_competition_ids(db, subscription.id))
    db.commit()

    # After the commit: the feed must not be rebuilt and cached before the subscription exists.
    cache.delete(cache_key(user.ical_token))
    # FR-8, NFR-2: fetch its events now instead of waiting for the daily sync.
    for competition_id in sorted(stale):
        enqueue_sync(competition_id)
    db.refresh(subscription)
    return subscription


@router.delete("/subscriptions/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_subscription(
    subscription_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    cache: Cache = Depends(get_cache),
) -> Response:
    svc.delete_subscription(db, user, subscription_id)
    db.commit()
    cache.delete(cache_key(user.ical_token))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/calendar", response_model=list[EventResponse])
def read_calendar(
    start: datetime | None = Query(None, description="Start of the range, inclusive (ISO 8601). Default: now"),
    end: datetime | None = Query(None, description="End of the range, exclusive. Default: 30 days after start"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[Event]:
    """Your events (FR-3). Times are UTC; convert them with the ``timezone`` from ``GET /me`` (FR-4)."""
    start = _as_utc(start) if start else datetime.now(UTC)
    end = _as_utc(end) if end else start + DEFAULT_CALENDAR_WINDOW
    if not start < end <= start + MAX_CALENDAR_WINDOW:
        raise InvalidInputError(f"end must be after start and at most {MAX_CALENDAR_WINDOW.days} days later")
    return get_calendar_events(db, user.id, start, end)


def _as_utc(value: datetime) -> datetime:
    # A time without an offset is ambiguous; treat it as UTC rather than the server's zone.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
