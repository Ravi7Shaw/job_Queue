"""Runtime configuration, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    admin_key: str
    lease_seconds: int
    heartbeat_seconds: float
    shutdown_grace_seconds: int
    worker_poll_seconds: float
    partner_url: str
    enable_test_handlers: bool


def load_settings() -> Settings:
    return Settings(
        database_url=os.environ["DATABASE_URL"],
        admin_key=os.environ.get("ADMIN_KEY", ""),
        lease_seconds=int(os.environ.get("LEASE_SECONDS", "30")),
        heartbeat_seconds=float(os.environ.get("HEARTBEAT_SECONDS", "10")),
        shutdown_grace_seconds=int(os.environ.get("SHUTDOWN_GRACE_SECONDS", "30")),
        worker_poll_seconds=float(os.environ.get("WORKER_POLL_SECONDS", "1.0")),
        partner_url=os.environ.get("PARTNER_URL", "http://localhost:8001"),
        enable_test_handlers=os.environ.get("ENABLE_TEST_HANDLERS") == "1",
    )
