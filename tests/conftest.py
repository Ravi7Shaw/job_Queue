"""Shared fixtures. Integration tests need DATABASE_URL pointing at PostgreSQL."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text

from jobqueue import stats
from jobqueue.config import Settings
from jobqueue.db import make_engine

ROOT = Path(__file__).resolve().parents[1]
ADMIN_KEY = "test-admin-key"


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL must be set to run the integration tests")
    return url


@pytest.fixture(scope="session")
def migrated(database_url: str) -> str:
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return database_url


@pytest.fixture
def engine(migrated: str) -> Iterator[Engine]:
    eng = make_engine(migrated)
    with eng.begin() as conn:
        conn.execute(
            text("TRUNCATE jobs, job_attempts, workers, api_keys RESTART IDENTITY CASCADE")
        )
    stats.clear_cache()
    yield eng
    eng.dispose()


@pytest.fixture
def settings(migrated: str) -> Settings:
    return Settings(
        database_url=migrated,
        admin_key=ADMIN_KEY,
        lease_seconds=1,
        heartbeat_seconds=1,
        shutdown_grace_seconds=1,
        worker_poll_seconds=0.05,
        partner_url="http://127.0.0.1:9",
        enable_test_handlers=True,
    )
