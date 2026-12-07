"""Users and subscriptions, shared by the CLI and the API.

The API passes ids (clients pick them from catalog lists); the CLI passes slugs and names,
which ``follow`` resolves before calling ``create_subscription``. Validation lives in
``create_subscription`` so both entry points enforce the same rules.
"""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.security import hash_password
from app.models import Competition, Competitor, EventKind, Nation, Sport, Subscription, User
from app.models.user import generate_ical_token
from app.services.errors import AmbiguousError, ConflictError, InvalidInputError, NotFoundError

__all__ = ["AmbiguousError", "ConflictError", "InvalidInputError", "NotFoundError"]

MIN_PASSWORD_LENGTH = 10
# Argon2 cost grows with input length; a cap keeps huge passwords from being a cheap DoS.
MAX_PASSWORD_LENGTH = 128


def ical_url(user: User) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/calendar/{user.ical_token}.ics"


def validate_timezone(timezone: str) -> str:
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidInputError(f"Unknown time zone {timezone!r} (use an IANA name like 'America/Santiago')") from exc
    return timezone


def validate_password(password: str) -> str:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise InvalidInputError(
            f"Passwords must be between {MIN_PASSWORD_LENGTH} and {MAX_PASSWORD_LENGTH} characters"
        )
    return password


def create_user(db: Session, email: str, timezone: str = "UTC", password: str | None = None) -> User:
    validate_timezone(timezone)
    if get_user(db, email, missing_ok=True):
        raise ConflictError(f"A user with email {email!r} already exists")
    user = User(email=email.lower(), timezone=timezone)
    if password is not None:
        user.hashed_password = hash_password(validate_password(password))
    db.add(user)
    db.flush()
    return user


def get_user(db: Session, email: str, *, missing_ok: bool = False) -> User | None:
    user = db.scalar(select(User).where(User.email == email.lower()))
    if user is None and not missing_ok:
        raise NotFoundError(f"No user with email {email!r}")
    return user


def set_password(db: Session, user: User, password: str) -> None:
    user.hashed_password = hash_password(validate_password(password))
    db.flush()


def rotate_ical_token(db: Session, user: User) -> str:
    """Revokes the old feed URL immediately (ADR 0004)."""
    user.ical_token = generate_ical_token()
    db.flush()
    return ical_url(user)


def search_competitors(db: Session, query: str, sport_id: int | None = None, limit: int = 20) -> list[Competitor]:
    """Partial, case-insensitive match on name or short name."""
    pattern = f"%{query}%"
    stmt = (
        select(Competitor)
        .where(Competitor.name.ilike(pattern) | Competitor.short_name.ilike(pattern))
        .order_by(Competitor.name)
        .limit(limit)
    )
    if sport_id is not None:
        stmt = stmt.where(Competitor.sport_id == sport_id)
    return list(db.scalars(stmt))


def find_competitor(db: Session, name: str, sport_id: int | None = None) -> Competitor:
    """Exact (case-insensitive) name match first, then partial match; must resolve to one."""
    query = select(Competitor).order_by(Competitor.name)
    if sport_id is not None:
        query = query.where(Competitor.sport_id == sport_id)
    exact = list(db.scalars(query.where(func.lower(Competitor.name) == name.lower())))
    candidates = exact or search_competitors(db, name, sport_id, limit=10)
    if not candidates:
        raise NotFoundError(f"No competitor matches {name!r}. Has its competition been synced?")
    if len(candidates) > 1:
        names = ", ".join(c.name for c in candidates)
        raise AmbiguousError(f"{name!r} matches several competitors: {names}")
    return candidates[0]


def _find_by_slug(db: Session, model: type[Sport] | type[Competition], slug: str, sport_id: int | None = None):
    query = select(model).where(model.slug == slug)
    if model is Competition and sport_id is not None:
        query = query.where(Competition.sport_id == sport_id)
    rows = list(db.scalars(query))
    if not rows:
        raise NotFoundError(f"No {model.__tablename__[:-1]} with slug {slug!r}")
    if len(rows) > 1:
        raise AmbiguousError(f"Several competitions use slug {slug!r}; pass --sport too")
    return rows[0]


def _get[T](db: Session, model: type[T], row_id: int | None) -> T | None:
    if row_id is None:
        return None
    row = db.get(model, row_id)
    if row is None:
        raise NotFoundError(f"No {model.__tablename__.removesuffix('s')} with id {row_id}")
    return row


def create_subscription(
    db: Session,
    user: User,
    *,
    sport_id: int | None = None,
    competition_id: int | None = None,
    competitor_id: int | None = None,
    nation_id: int | None = None,
    event_kind_ids: list[int] | None = None,
) -> Subscription:
    """Create a subscription; every given filter must match (AND).

    A sport only narrows another filter: on its own it would mean every event of the sport.
    The filters must agree on one sport (a tennis player inside a football competition
    would match nothing, so it's rejected instead of silently doing nothing), and the
    event kinds must belong to that sport.
    """
    if not (competition_id or competitor_id or nation_id):
        raise InvalidInputError(
            "A subscription needs a competition, a competitor or a nation; a sport alone is too broad"
        )

    sport = _get(db, Sport, sport_id)
    competition = _get(db, Competition, competition_id)
    competitor = _get(db, Competitor, competitor_id)
    _get(db, Nation, nation_id)

    sports = {row.sport_id for row in (competition, competitor) if row} | ({sport.id} if sport else set())
    if len(sports) > 1:
        raise InvalidInputError("The sport, competition and competitor of a subscription must be of the same sport")

    kinds = list(db.scalars(select(EventKind).where(EventKind.id.in_(event_kind_ids or []))))
    if len(kinds) != len(set(event_kind_ids or [])):
        raise NotFoundError("Unknown event kind id")
    if kinds and not sports:
        raise InvalidInputError("Event kinds need a sport, competition or competitor to belong to")
    if any(kind.sport_id not in sports for kind in kinds):
        valid = db.scalars(select(EventKind.slug).where(EventKind.sport_id.in_(sports)))
        raise InvalidInputError(
            f"Event kinds must belong to the subscription's sport; valid kinds: {', '.join(valid)}"
        )

    subscription = Subscription(
        user_id=user.id,
        sport_id=sport_id,
        competition_id=competition_id,
        competitor_id=competitor_id,
        nation_id=nation_id,
        event_kinds=kinds,
    )
    db.add(subscription)
    db.flush()
    return subscription


def follow(
    db: Session,
    user: User,
    *,
    sport: str | None = None,
    competition: str | None = None,
    competitor: str | None = None,
    kinds: list[str] | None = None,
) -> Subscription:
    """CLI flavour of ``create_subscription``: resolves slugs and names to ids first."""
    if not (competition or competitor):
        raise InvalidInputError("A subscription needs a competition or a competitor; a sport alone is too broad")

    sport_row = _find_by_slug(db, Sport, sport) if sport else None
    sport_id = sport_row.id if sport_row else None
    competition_row = _find_by_slug(db, Competition, competition, sport_id) if competition else None
    sport_id = sport_id or (competition_row.sport_id if competition_row else None)
    competitor_row = find_competitor(db, competitor, sport_id) if competitor else None
    sport_id = sport_id or (competitor_row.sport_id if competitor_row else None)

    kind_ids = []
    for slug in kinds or []:
        kind_id = db.scalar(select(EventKind.id).where(EventKind.sport_id == sport_id, EventKind.slug == slug))
        if kind_id is None:
            valid = db.scalars(select(EventKind.slug).where(EventKind.sport_id == sport_id))
            raise NotFoundError(f"Unknown event kind {slug!r}; valid kinds: {', '.join(valid)}")
        kind_ids.append(kind_id)

    return create_subscription(
        db,
        user,
        sport_id=sport_row.id if sport_row else None,
        competition_id=competition_row.id if competition_row else None,
        competitor_id=competitor_row.id if competitor_row else None,
        event_kind_ids=kind_ids,
    )


def list_subscriptions(db: Session, user: User) -> list[Subscription]:
    query = (
        select(Subscription)
        .where(Subscription.user_id == user.id)
        .options(
            selectinload(Subscription.sport),
            selectinload(Subscription.competition),
            selectinload(Subscription.competitor),
            selectinload(Subscription.nation),
            selectinload(Subscription.event_kinds),
        )
        .order_by(Subscription.id)
    )
    return list(db.scalars(query))


def delete_subscription(db: Session, user: User, subscription_id: int) -> None:
    subscription = db.get(Subscription, subscription_id)
    # Someone else's subscription gets the same error as a missing one: an id must not
    # reveal that it exists (BOLA/IDOR, OWASP API1).
    if subscription is None or subscription.user_id != user.id:
        raise NotFoundError(f"No subscription with id {subscription_id}")
    db.delete(subscription)
    db.flush()


def describe(db: Session, subscription: Subscription) -> str:
    parts = []
    if subscription.sport_id:
        parts.append(f"sport={db.get(Sport, subscription.sport_id).slug}")
    if subscription.competition_id:
        parts.append(f"competition={db.get(Competition, subscription.competition_id).slug}")
    if subscription.competitor_id:
        parts.append(f"competitor={db.get(Competitor, subscription.competitor_id).name}")
    if subscription.nation_id:
        parts.append(f"nation={db.get(Nation, subscription.nation_id).code}")
    kinds = ",".join(k.slug for k in subscription.event_kinds) or "all"
    return f"#{subscription.id}: {' AND '.join(parts)} (kinds: {kinds})"
