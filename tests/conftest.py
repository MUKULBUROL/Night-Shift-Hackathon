"""Shared test configuration and fixtures."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from packages.domain.config import Settings
from packages.domain.db.base import Base


def make_test_settings(**overrides: object) -> Settings:
    """Construct isolated Settings for unit/API tests without reading host .env."""
    defaults: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "database_url": os.getenv(
            "TEST_DATABASE_URL",
            "postgresql+psycopg://caretaker:caretaker_dev@localhost:5432/caretaker",
        ),
        "redis_url": os.getenv("TEST_REDIS_URL", "redis://localhost:6379/0"),
        "session_signing_key": "test-signing-key-at-least-32-characters-long",
        "github_webhook_secret": "test-webhook-secret-value",
        "caretaker_internal_token": "test-internal-bridge-token-at-least-32-chars",
        "gemini_api_key": "",
        "sandbox_provider": "mock",
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


async def is_postgres_reachable(database_url: str) -> bool:
    """Check whether PostgreSQL is reachable for integration tests."""
    engine = create_async_engine(database_url, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except (SQLAlchemyError, OSError):
        return False
    finally:
        await engine.dispose()


@pytest.fixture
def test_settings() -> Settings:
    return make_test_settings()


@pytest.fixture
def random_uuid():
    return uuid4()


class FakeAsyncSession:
    """Minimal AsyncSession double for pure route/handler unit tests."""

    def __init__(self, *, healthy: bool = True) -> None:
        self.healthy = healthy
        self.added: list[object] = []
        self.committed = False

    async def execute(self, statement: object, *args: object, **kwargs: object) -> object:
        if not self.healthy:
            raise RuntimeError("Simulated database outage")
        return None

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.committed = True

    async def refresh(self, obj: object) -> None:
        return None


def override_db_dependency(session: FakeAsyncSession | AsyncSession | object):
    async def _get_db():
        yield session

    return _get_db


class SyncSessionAsAsync:
    """Test helper exposing an in-memory SQLite SQLAlchemy Session with async methods."""

    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    async def execute(self, statement: object, *args: object, **kwargs: object) -> object:
        return self._sync.execute(statement, *args, **kwargs)  # type: ignore[arg-type]

    def add(self, obj: object) -> None:
        self._sync.add(obj)

    async def flush(self) -> None:
        self._sync.flush()

    async def commit(self) -> None:
        self._sync.commit()

    async def rollback(self) -> None:
        self._sync.rollback()

    async def refresh(self, obj: object) -> None:
        self._sync.refresh(obj)


@pytest.fixture
def sqlite_async_session():
    """Provide an isolated in-memory SQLite database initialized with all ORM tables."""
    from packages.domain.db import models as _models  # noqa: F401

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    sync_session = factory()
    try:
        yield SyncSessionAsAsync(sync_session)
    finally:
        sync_session.close()
        engine.dispose()
