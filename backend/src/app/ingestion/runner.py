"""Which competitions to sync, and syncing one from all of its sources.

Shared by the CLI (``app.scripts.sync``) and the Celery tasks, so both behave the same.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, union
from sqlalchemy.orm import Session

from app.ingestion.registry import get_provider
from app.ingestion.sync import SyncResult, sync_competition
from app.models import (
    Competition,
    CompetitionExternalRef,
    Competitor,
    Event,
    EventParticipant,
    Subscription,
    SyncState,
)
from app.models.enums import DataSource, SyncStatus

# NFR-2: a competition synced more recently than this isn't synced again on subscribe.
FRESHNESS = timedelta(hours=24)


def followed_competition_ids(db: Session, subscription_id: int | None = None) -> set[int]:
    """Competitions with at least one direct or indirect subscriber (on-demand ingestion, design.md §3.3).

    Indirect: a followed sport pulls in all its competitions; a followed competitor or
    nation pulls in the competitions where it already has events. With ``subscription_id``,
    only the competitions that one subscription involves.
    """
    direct = select(Subscription.competition_id).where(Subscription.competition_id.is_not(None))
    by_sport = select(Competition.id).join(Subscription, Subscription.sport_id == Competition.sport_id)
    by_competitor = (
        select(Event.competition_id)
        .join(EventParticipant)
        .join(Subscription, Subscription.competitor_id == EventParticipant.competitor_id)
    )
    by_nation = (
        select(Event.competition_id)
        .join(EventParticipant)
        .join(Competitor)
        .join(Subscription, Subscription.nation_id == Competitor.nation_id)
    )
    queries = [direct, by_sport, by_competitor, by_nation]
    if subscription_id is not None:
        queries = [q.where(Subscription.id == subscription_id) for q in queries]
    rows = db.scalars(union(*queries))
    return {competition_id for competition_id in rows if competition_id is not None}


def syncable_competition_ids(db: Session) -> set[int]:
    """Every competition that has at least one data source."""
    return set(db.scalars(select(CompetitionExternalRef.competition_id).distinct()))


def stale_competition_ids(db: Session, competition_ids: set[int], now: datetime | None = None) -> set[int]:
    """The syncable competitions among ``competition_ids`` with a source not synced successfully lately (NFR-2)."""
    if not competition_ids:
        return set()
    cutoff = (now or datetime.now(UTC)) - FRESHNESS
    sources = db.execute(
        select(CompetitionExternalRef.competition_id, CompetitionExternalRef.source).where(
            CompetitionExternalRef.competition_id.in_(competition_ids)
        )
    ).all()
    fresh = set(
        db.execute(
            select(SyncState.competition_id, SyncState.source).where(
                SyncState.competition_id.in_(competition_ids),
                SyncState.last_status == SyncStatus.SUCCESS,
                SyncState.last_synced_at >= cutoff,
            )
        ).all()
    )
    return {competition_id for competition_id, source in sources if (competition_id, source) not in fresh}


def sync_from_all_sources(db: Session, competition: Competition) -> dict[DataSource, SyncResult]:
    sources = db.scalars(
        select(CompetitionExternalRef.source).where(CompetitionExternalRef.competition_id == competition.id)
    )
    return {source: sync_competition(db, competition, get_provider(source)) for source in sources}
