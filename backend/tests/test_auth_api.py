"""Sign-up, login, refresh and logout (FR-1, NFR-7, ADR 0006)."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import RefreshToken
from app.services import auth
from tests.conftest import PASSWORD


@pytest.fixture
def registered(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "Me@Example.com", "password": PASSWORD, "timezone": "America/Santiago"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _me(client: TestClient, access_token: str):
    return client.get("/api/v1/me", headers={"Authorization": f"Bearer {access_token}"})


def test_register_returns_the_user_without_secrets(registered: dict) -> None:
    assert registered["email"] == "me@example.com"
    assert registered["timezone"] == "America/Santiago"
    assert not {"hashed_password", "password", "ical_token"} & registered.keys()


def test_register_rejects_a_duplicate_email(client: TestClient, registered: dict) -> None:
    response = client.post("/api/v1/auth/register", json={"email": "me@example.com", "password": PASSWORD})

    assert response.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"email": "not-an-email", "password": PASSWORD}, id="email"),
        pytest.param({"email": "me@example.com", "password": "short"}, id="short password"),
        pytest.param({"email": "me@example.com", "password": PASSWORD, "timezone": "Mars/Olympus"}, id="timezone"),
    ],
)
def test_register_validates_input(client: TestClient, body: dict) -> None:
    assert client.post("/api/v1/auth/register", json=body).status_code == 422


def test_login_gives_tokens_that_open_me(client: TestClient, registered: dict, login) -> None:
    tokens = login()

    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == 15 * 60
    assert _me(client, tokens["access_token"]).json()["email"] == "me@example.com"


def test_wrong_password_and_unknown_email_look_the_same(client: TestClient, registered: dict) -> None:
    wrong_password = client.post("/api/v1/auth/token", data={"username": "me@example.com", "password": "x" * 12})
    unknown_email = client.post("/api/v1/auth/token", data={"username": "who@example.com", "password": "x" * 12})

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()


def test_user_without_password_cannot_log_in(client: TestClient, db: Session) -> None:
    from app.services.subscriptions import create_user

    create_user(db, "cli@example.com")

    response = client.post("/api/v1/auth/token", data={"username": "cli@example.com", "password": PASSWORD})
    assert response.status_code == 401


def test_repeated_failures_are_rate_limited(client: TestClient, registered: dict) -> None:
    for _ in range(auth.MAX_FAILED_LOGINS):
        client.post("/api/v1/auth/token", data={"username": "me@example.com", "password": "x" * 12})

    # Even the right password is refused until the window passes.
    response = client.post("/api/v1/auth/token", data={"username": "me@example.com", "password": PASSWORD})
    assert response.status_code == 429


def test_a_successful_login_resets_the_failure_count(client: TestClient, registered: dict, login) -> None:
    for _ in range(auth.MAX_FAILED_LOGINS - 1):
        client.post("/api/v1/auth/token", data={"username": "me@example.com", "password": "x" * 12})
    login()
    client.post("/api/v1/auth/token", data={"username": "me@example.com", "password": "x" * 12})

    login()  # would be 429 if the earlier failures still counted


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer not-a-jwt"])
def test_me_requires_a_valid_token(client: TestClient, header: str) -> None:
    response = client.get("/api/v1/me", headers={"Authorization": header} if header else {})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_deactivated_user_loses_access_immediately(client: TestClient, db: Session, registered: dict, login) -> None:
    from app.models import User

    access_token = login()["access_token"]
    db.get(User, registered["id"]).is_active = False
    db.flush()

    assert _me(client, access_token).status_code == 401


def test_refresh_rotates_the_token(client: TestClient, registered: dict, login) -> None:
    first = login()

    second = client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})

    assert second.status_code == 200
    assert second.json()["refresh_token"] != first["refresh_token"]
    assert _me(client, second.json()["access_token"]).status_code == 200


def test_reusing_a_rotated_token_ends_the_session(client: TestClient, registered: dict, login) -> None:
    stolen = login()["refresh_token"]
    newest = client.post("/api/v1/auth/refresh", json={"refresh_token": stolen}).json()["refresh_token"]

    # The thief (or the user) presents the old token again...
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": stolen}).status_code == 401
    # ...so the newest one of that session stops working too.
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": newest}).status_code == 401


def test_reuse_only_ends_that_session(client: TestClient, registered: dict, login) -> None:
    phone, laptop = login()["refresh_token"], login()["refresh_token"]
    client.post("/api/v1/auth/refresh", json={"refresh_token": phone})
    client.post("/api/v1/auth/refresh", json={"refresh_token": phone})

    assert client.post("/api/v1/auth/refresh", json={"refresh_token": laptop}).status_code == 200


def test_logout_revokes_the_session(client: TestClient, registered: dict, login) -> None:
    refresh_token = login()["refresh_token"]

    assert client.post("/api/v1/auth/logout", json={"refresh_token": refresh_token}).status_code == 204
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token}).status_code == 401


def test_logout_with_an_unknown_token_still_succeeds(client: TestClient) -> None:
    assert client.post("/api/v1/auth/logout", json={"refresh_token": "made-up"}).status_code == 204


def test_expired_refresh_token_is_rejected(db: Session, registered: dict) -> None:
    from app.models import User

    user = db.get(User, registered["id"])
    pair = auth.issue_tokens(db, user, now=datetime.now(UTC) - timedelta(days=31))

    with pytest.raises(auth.AuthenticationError):
        auth.refresh(db, pair.refresh_token)


def test_refresh_tokens_are_stored_hashed(db: Session, registered: dict, login) -> None:
    refresh_token = login()["refresh_token"]

    stored = db.scalars(select(RefreshToken.token_hash)).all()
    assert refresh_token not in stored
    assert len(stored) == 1


def test_purge_keeps_tokens_that_still_detect_reuse(db: Session, registered: dict) -> None:
    from app.models import User

    user = db.get(User, registered["id"])
    now = datetime.now(UTC)
    old = auth.issue_tokens(db, user, now=now - timedelta(days=60))  # expired a month ago
    current = auth.issue_tokens(db, user, now=now)
    auth.refresh(db, current.refresh_token, now=now)  # `current` is now used, but not expired

    assert auth.purge_refresh_tokens(db, now=now) == 1
    with pytest.raises(auth.AuthenticationError):
        auth.refresh(db, old.refresh_token, now=now)
    remaining = db.scalars(select(RefreshToken).order_by(RefreshToken.id)).all()
    assert len(remaining) == 2 and remaining[0].used_at is not None
