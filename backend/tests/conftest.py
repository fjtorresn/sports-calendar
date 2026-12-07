from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from app.api.deps import get_sync_enqueuer
from app.api.main import app
from app.core.cache import get_cache
from app.core.config import get_settings
from app.core.database import get_db

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _test_database_url() -> URL:
    """A dedicated database, so tests never touch development data."""
    url = make_url(get_settings().database_url)
    if not url.database.endswith("_test"):
        url = url.set(database=f"{url.database}_test")
    return url


def _recreate_database(url: URL) -> None:
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """Fresh database per test run, built by the real migrations (which tests them too)."""
    url = _test_database_url()
    _recreate_database(url)

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    command.upgrade(config, "head")

    engine = create_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    """Session inside a transaction that is rolled back after each test.

    ``create_savepoint`` lets the code under test call ``commit()`` freely: it only
    releases a savepoint, and the outer rollback still undoes everything.
    """
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection, join_transaction_mode="create_savepoint")
        try:
            yield session
        finally:
            session.close()
            transaction.rollback()


class MemoryCache:
    """Stands in for Redis in tests (TTL ignored)."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self.data.get(key)

    def set(self, key: str, value: bytes, ttl_seconds: int) -> None:
        self.data[key] = value

    def delete(self, key: str) -> None:
        self.data.pop(key, None)

    def incr(self, key: str, ttl_seconds: int) -> int:
        count = int(self.data.get(key, b"0")) + 1
        self.data[key] = str(count).encode()
        return count


@pytest.fixture
def cache() -> MemoryCache:
    return MemoryCache()


@pytest.fixture
def enqueued() -> list[int]:
    """Competition ids the API asked to sync, instead of sending them to Celery."""
    return []


@pytest.fixture
def client(db: Session, cache: MemoryCache, enqueued: list[int]) -> Iterator[TestClient]:
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_cache] = lambda: cache
    app.dependency_overrides[get_sync_enqueuer] = lambda: enqueued.append
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


PASSWORD = "correct horse battery"


@pytest.fixture
def login(client: TestClient):
    """Register a user and return a function that logs them in, giving the token response."""

    def _login(email: str = "me@example.com", password: str = PASSWORD) -> dict:
        response = client.post("/api/v1/auth/token", data={"username": email, "password": password})
        assert response.status_code == 200, response.text
        return response.json()

    return _login


@pytest.fixture
def auth_headers(client: TestClient, login) -> dict[str, str]:
    client.post("/api/v1/auth/register", json={"email": "me@example.com", "password": PASSWORD})
    return {"Authorization": f"Bearer {login()['access_token']}"}
