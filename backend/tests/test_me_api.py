"""The authenticated user's profile, iCal URL, subscriptions and calendar (FR-2, FR-3, FR-7, FR-8)."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.calendar import cache_key
from app.models import CompetitionExternalRef, SyncState, User
from app.models.enums import DataSource, SyncStatus
from app.services import subscriptions as svc
from tests.conftest import MemoryCache
from tests.factories import (
    make_competition,
    make_competitor,
    make_event,
    make_event_kind,
    make_nation,
    make_sport,
    make_subscription,
    make_user,
)


@pytest.fixture
def me(db: Session, auth_headers: dict) -> User:
    return svc.get_user(db, "me@example.com")


def _with_source(db: Session, competition, synced_at: datetime | None = None) -> None:
    db.add(
        CompetitionExternalRef(
            competition_id=competition.id, source=DataSource.FOOTBALL_DATA, external_id=f"C{competition.id}"
        )
    )
    if synced_at:
        db.add(
            SyncState(
                competition_id=competition.id,
                source=DataSource.FOOTBALL_DATA,
                last_status=SyncStatus.SUCCESS,
                last_synced_at=synced_at,
            )
        )
    db.flush()


def test_update_timezone(client: TestClient, auth_headers: dict) -> None:
    response = client.patch("/api/v1/me", json={"timezone": "Europe/Madrid"}, headers=auth_headers)

    assert response.json()["timezone"] == "Europe/Madrid"
    bad = client.patch("/api/v1/me", json={"timezone": "Mars/Olympus"}, headers=auth_headers)
    assert bad.status_code == 422


def test_rotating_the_ical_url(client: TestClient, auth_headers: dict, me: User, cache: MemoryCache) -> None:
    old_url = client.get("/api/v1/me/ical", headers=auth_headers).json()["url"]
    old_path = old_url.removeprefix("http://localhost:8000")
    cache.set(cache_key(me.ical_token), b"cached feed", 60)
    assert client.get(old_path).status_code == 200

    new_url = client.post("/api/v1/me/ical/rotate", headers=auth_headers).json()["url"]

    assert new_url != old_url
    assert client.get(old_path).status_code == 404
    assert cache.data == {}


def test_subscribe_to_a_competitor_in_a_competition(db: Session, client: TestClient, auth_headers: dict) -> None:
    football = make_sport(db)
    competition = make_competition(db, football, "Champions League")
    barcelona = make_competitor(db, football, "FC Barcelona")

    response = client.post(
        "/api/v1/me/subscriptions",
        json={"competition_id": competition.id, "competitor_id": barcelona.id},
        headers=auth_headers,
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["competition"]["name"] == "Champions League"
    assert body["competitor"]["name"] == "FC Barcelona"
    assert body["sport"] is None and body["event_kinds"] == []


def test_subscribe_to_selected_kinds(db: Session, client: TestClient, auth_headers: dict) -> None:
    f1 = make_sport(db)
    championship = make_competition(db, f1)
    race = make_event_kind(db, f1, "race")
    make_event_kind(db, f1, "practice", is_default=False)

    response = client.post(
        "/api/v1/me/subscriptions",
        json={"competition_id": championship.id, "event_kind_ids": [race.id]},
        headers=auth_headers,
    )

    assert [k["slug"] for k in response.json()["event_kinds"]] == ["race"]


@pytest.mark.parametrize(
    "build_body",
    [
        pytest.param(lambda ids: {}, id="no filter"),
        pytest.param(lambda ids: {"sport_id": ids["football"]}, id="sport alone"),
        pytest.param(lambda ids: {"nation_id": ids["nation"]}, id="nation not offered yet"),
        pytest.param(lambda ids: {"event_kind_ids": [ids["race"]]}, id="kinds only"),
        pytest.param(
            lambda ids: {"competition_id": ids["cl"], "event_kind_ids": [ids["race"]]}, id="kind of another sport"
        ),
        pytest.param(lambda ids: {"competition_id": ids["cl"], "competitor_id": ids["driver"]}, id="mixed sports"),
    ],
)
def test_invalid_subscriptions_are_rejected(db: Session, client: TestClient, auth_headers: dict, build_body) -> None:
    football, f1 = make_sport(db), make_sport(db)
    ids = {
        "football": football.id,
        "race": make_event_kind(db, f1, "race").id,
        "cl": make_competition(db, football).id,
        "driver": make_competitor(db, f1).id,
        "nation": make_nation(db).id,
    }

    response = client.post("/api/v1/me/subscriptions", json=build_body(ids), headers=auth_headers)

    assert response.status_code == 422, response.text


def test_unknown_ids_give_404(client: TestClient, auth_headers: dict) -> None:
    response = client.post("/api/v1/me/subscriptions", json={"competition_id": 999_999}, headers=auth_headers)

    assert response.status_code == 404


def test_list_only_shows_my_subscriptions(db: Session, client: TestClient, auth_headers: dict, me: User) -> None:
    competition = make_competition(db, make_sport(db))
    mine = make_subscription(db, me, competition_id=competition.id)
    make_subscription(db, make_user(db), competition_id=competition.id)

    response = client.get("/api/v1/me/subscriptions", headers=auth_headers)

    assert [s["id"] for s in response.json()] == [mine.id]


def test_delete_my_subscription(db: Session, client: TestClient, auth_headers: dict, me: User) -> None:
    subscription = make_subscription(db, me, competition_id=make_competition(db, make_sport(db)).id)

    assert client.delete(f"/api/v1/me/subscriptions/{subscription.id}", headers=auth_headers).status_code == 204
    assert client.get("/api/v1/me/subscriptions", headers=auth_headers).json() == []


def test_someone_elses_subscription_looks_missing(db: Session, client: TestClient, auth_headers: dict) -> None:
    """BOLA/IDOR: guessing another user's id must not reveal or touch their data."""
    theirs = make_subscription(db, make_user(db), competition_id=make_competition(db, make_sport(db)).id)

    response = client.delete(f"/api/v1/me/subscriptions/{theirs.id}", headers=auth_headers)

    assert response.status_code == 404
    assert response.json() == {"detail": f"No subscription with id {theirs.id}"}  # same as a missing id
    assert db.get(type(theirs), theirs.id) is not None


def test_subscribing_syncs_only_stale_competitions(
    db: Session, client: TestClient, auth_headers: dict, enqueued: list[int]
) -> None:
    football = make_sport(db)
    match = make_event_kind(db, football)
    barcelona = make_competitor(db, football, "FC Barcelona")
    never_synced, synced_today, synced_last_week, no_source = (make_competition(db, football) for _ in range(4))
    for competition in (never_synced, synced_today, synced_last_week, no_source):
        make_event(db, match, competition=competition, participants=(barcelona,))
    make_competition(db, football)  # Barcelona doesn't play here: never synced for this subscription
    now = datetime.now(UTC)
    _with_source(db, never_synced)
    _with_source(db, synced_today, now - timedelta(hours=2))
    _with_source(db, synced_last_week, now - timedelta(days=7))

    client.post("/api/v1/me/subscriptions", json={"competitor_id": barcelona.id}, headers=auth_headers)

    assert enqueued == sorted([never_synced.id, synced_last_week.id])


def test_subscription_changes_clear_the_cached_feed(
    db: Session, client: TestClient, auth_headers: dict, me: User, cache: MemoryCache
) -> None:
    cache.set(cache_key(me.ical_token), b"stale feed", 60)

    competition = make_competition(db, make_sport(db))
    created = client.post("/api/v1/me/subscriptions", json={"competition_id": competition.id}, headers=auth_headers)
    assert cache.data == {}

    cache.set(cache_key(me.ical_token), b"stale feed", 60)
    client.delete(f"/api/v1/me/subscriptions/{created.json()['id']}", headers=auth_headers)
    assert cache.data == {}


def test_calendar_returns_my_events_in_the_range(
    db: Session, client: TestClient, auth_headers: dict, me: User
) -> None:
    football = make_sport(db)
    match = make_event_kind(db, football)
    barcelona = make_competitor(db, football, "FC Barcelona")
    make_subscription(db, me, competitor_id=barcelona.id)
    start = datetime(2026, 11, 1, tzinfo=UTC)
    inside = make_event(db, match, participants=(barcelona,), start_time=start + timedelta(days=3))
    make_event(db, match, participants=(barcelona,), start_time=start + timedelta(days=40))
    make_event(db, match, start_time=start + timedelta(days=3))  # not Barcelona

    response = client.get(
        "/api/v1/me/calendar",
        params={"start": start.isoformat(), "end": (start + timedelta(days=30)).isoformat()},
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert [e["id"] for e in response.json()] == [inside.id]
    assert response.json()[0]["participants"][0]["competitor"]["name"] == "FC Barcelona"


@pytest.mark.parametrize("days", [-1, 400])
def test_calendar_rejects_bad_ranges(client: TestClient, auth_headers: dict, days: int) -> None:
    start = datetime(2026, 11, 1, tzinfo=UTC)
    params = {"start": start.isoformat(), "end": (start + timedelta(days=days)).isoformat()}

    assert client.get("/api/v1/me/calendar", params=params, headers=auth_headers).status_code == 422


def test_search_competitors(db: Session, client: TestClient) -> None:
    football = make_sport(db, "football")
    make_competitor(db, football, "FC Barcelona")
    make_competitor(db, football, "Real Madrid CF")
    make_competitor(db, make_sport(db), "Barcelona Dragons")

    response = client.get("/api/v1/catalog/competitors", params={"q": "barcel", "sport": "football"})

    assert [c["name"] for c in response.json()] == ["FC Barcelona"]
