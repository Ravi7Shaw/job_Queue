"""Handler registry and the built-in job types.

A handler receives a JobContext and the payload. It returns a result dict, or
raises PermanentError or RetryableError. Partner calls use the job id as the
partner idempotency key (design obligation O-01).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from jobqueue.config import Settings
from jobqueue.errors import PermanentError, RetryableError


@dataclass(frozen=True)
class JobContext:
    job_id: str
    attempt: int
    partner_url: str
    checkpoint: Callable[[], None]


Handler = Callable[[JobContext, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class JobType:
    name: str
    handler: Handler
    timeout_seconds: int = 60
    max_attempts: int = 5


class Registry:
    def __init__(self, types: list[JobType]) -> None:
        self._types = {t.name: t for t in types}

    def get(self, name: str) -> JobType | None:
        return self._types.get(name)

    def names(self) -> list[str]:
        return sorted(self._types)


def _retry_after(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        return None


def send_email(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Send one email through the partner API. The partner key is the job id."""
    ctx.checkpoint()
    try:
        response = httpx.post(
            f"{ctx.partner_url}/calls",
            json={"job_id": ctx.job_id, "kind": "email", "to": payload.get("to")},
            headers={"Idempotency-Key": ctx.job_id},
            timeout=5.0,
        )
    except httpx.TransportError as exc:
        raise RetryableError(f"partner unreachable: {exc}") from exc
    if response.status_code == 429 or response.status_code >= 500:
        raise RetryableError(
            f"partner returned {response.status_code}",
            retry_after=_retry_after(response.headers.get("Retry-After")),
        )
    if response.status_code >= 400:
        raise PermanentError(f"partner rejected the call: {response.status_code}")
    ctx.checkpoint()
    body: dict[str, Any] = response.json()
    return {"partner_receipt": body.get("receipt_id")}


def resize_image(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Stand-in for real image work: a short, checkpointed computation."""
    width = payload.get("width")
    if not isinstance(width, int) or width <= 0:
        raise PermanentError("width must be a positive integer")
    for _ in range(3):
        ctx.checkpoint()
        time.sleep(0.01)
    return {"width": width}


def noop(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
    ctx.checkpoint()
    return {}


def crash(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Test-only poison pill: kills its own process on every attempt."""
    os._exit(17)


def build_registry(settings: Settings) -> Registry:
    types = [
        JobType("send_email", send_email, timeout_seconds=30, max_attempts=5),
        JobType("resize_image", resize_image, timeout_seconds=60, max_attempts=3),
        JobType("noop", noop, timeout_seconds=10, max_attempts=3),
    ]
    if settings.enable_test_handlers:
        types.append(JobType("crash_test", crash, timeout_seconds=10, max_attempts=2))
    return Registry(types)
