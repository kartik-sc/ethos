import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url


class _TestEnv(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")
    test_database_url: str


# Point the app at the test database before any app module reads settings.
TEST_DATABASE_URL = _TestEnv().test_database_url

# The suite drops and truncates every table, so it refuses anything that is not clearly a
# throwaway test database, e.g. TEST_DATABASE_URL copied from DATABASE_URL by mistake.
_test_db_name = make_url(TEST_DATABASE_URL).database or ""
if "test" not in _test_db_name:
    raise RuntimeError(f"TEST_DATABASE_URL must name a test database, got {_test_db_name!r}")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["ENVIRONMENT"] = "test"
# Sign-in settings are pinned so a developer's real .env (Google credentials, dev login) cannot
# change what the suite exercises.
OWNER_EMAIL = os.environ["OWNER_EMAIL"] = "owner@example.com"
os.environ.update(
    {
        "GOOGLE_CLIENT_ID": "",
        "GOOGLE_CLIENT_SECRET": "",
        "AUTH_DEV_LOGIN": "false",
        "PUBLIC_BASE_URL": "http://localhost:8080",
        "EXTRA_ALLOWED_ORIGINS": "",
        "SESSION_IDLE_DAYS": "14",
        "SESSION_MAX_DAYS": "30",
    }
)

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.db import get_engine, get_sessionmaker  # noqa: E402

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def _ensure_database_exists(url: str) -> None:
    target = make_url(url)
    admin = create_engine(
        target.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 5},
    )
    with admin.connect() as connection:
        exists = connection.scalar(
            text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": target.database}
        )
        if not exists:
            connection.execute(text(f'CREATE DATABASE "{target.database}"'))
    admin.dispose()


@pytest.fixture(scope="session")
def migrated_database() -> Iterator[None]:
    _ensure_database_exists(TEST_DATABASE_URL)
    config = Config(str(ALEMBIC_INI))
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    yield
    get_engine().dispose()
    command.downgrade(config, "base")


def _truncate(db_session: Session) -> None:
    tables = ", ".join(
        (
            "service_heartbeats",
            "tasks",
            "projects",
            "goals",
            "habits",
            "inbox_items",
            "preferences",
            "quotes",
            "notes",
            "note_folders",
            "tags",
            "integration_tokens",
            "calendar_blocks",
            "owner",
            "auth_sessions",
        )
    )
    db_session.execute(text(f"TRUNCATE {tables} CASCADE"))
    db_session.commit()


@pytest.fixture
def session(migrated_database: None) -> Iterator[Session]:
    with get_sessionmaker()() as db_session:
        # Before as well as after: migrations seed data (the LeetCode habit).
        _truncate(db_session)
        yield db_session
        db_session.rollback()
        _truncate(db_session)


@pytest.fixture
def anonymous_client(session: Session) -> Iterator[TestClient]:
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def client(session: Session, anonymous_client: TestClient) -> TestClient:
    """A browser signed in as the owner, sending its CSRF token on every request."""
    from app.auth import service
    from app.core.config import get_settings

    settings = get_settings()
    row, raw = service.open_session(
        session, service.GOOGLE, OWNER_EMAIL, datetime.now(UTC), settings
    )
    anonymous_client.cookies.set(settings.session_cookie_name, raw)
    anonymous_client.headers["X-CSRF-Token"] = row.csrf_token
    return anonymous_client
