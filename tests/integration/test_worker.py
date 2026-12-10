"""One worker running one job: outcomes recorded correctly for each handler result."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine, text

from jobqueue import repo
from jobqueue.config import Settings
from jobqueue.errors import PermanentError, RetryableError
from jobqueue.fingerprint import request_fingerprint
from jobqueue.handlers import JobContext, JobType, Registry
from jobqueue.worker import Worker


def enqueue(engine: Engine, key: str, name: str, max_attempts: int = 3) -> str:
    job, _ = repo.submit(
        engine,
        namespace="acme",
        key=key,
        job_name=name,
        payload={"width": 10},
        priority=0,
        run_at=None,
        max_attempts=max_attempts,
        fingerprint=request_fingerprint(name, {"width": 10}, 0, None),
    )
    return str(job["id"])


def worker_with(settings: Settings, engine: Engine, types: list[JobType]) -> Worker:
    return Worker(settings, engine, Registry(types))


def handler(fn: Callable[[JobContext, dict[str, Any]], dict[str, Any]], **kw: int) -> JobType:
    return JobType(
        name="job",
        handler=fn,
        timeout_seconds=kw.get("timeout", 10),
        max_attempts=kw.get("max_attempts", 3),
    )


def status_of(engine: Engine, job_id: str) -> str:
    with engine.connect() as conn:
        return str(
            conn.execute(
                text("SELECT status FROM jobs WHERE id = CAST(:id AS uuid)"), {"id": job_id}
            ).scalar_one()
        )


def test_success_records_the_result(engine: Engine, settings: Settings) -> None:
    job_id = enqueue(engine, "ok", "job")
    worker = worker_with(settings, engine, [handler(lambda ctx, p: {"done": p["width"]})])
    assert worker.run_once()
    assert status_of(engine, job_id) == "succeeded"
    stored = repo.get_job(engine, "acme", job_id)
    assert stored is not None and stored["result"] == {"done": 10}


def test_retryable_error_schedules_another_attempt(engine: Engine, settings: Settings) -> None:
    job_id = enqueue(engine, "retry", "job", max_attempts=3)

    def flaky(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
        raise RetryableError("partner busy", retry_after=0)

    worker_with(settings, engine, [handler(flaky)]).run_once()
    assert status_of(engine, job_id) == "queued"


def test_retryable_error_at_the_budget_is_dead(engine: Engine, settings: Settings) -> None:
    job_id = enqueue(engine, "budget", "job", max_attempts=1)

    def flaky(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
        raise RetryableError("partner busy")

    worker_with(settings, engine, [handler(flaky)]).run_once()
    assert status_of(engine, job_id) == "dead"


def test_permanent_error_is_dead_at_once(engine: Engine, settings: Settings) -> None:
    job_id = enqueue(engine, "perm", "job", max_attempts=5)

    def invalid(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
        raise PermanentError("bad input")

    worker_with(settings, engine, [handler(invalid)]).run_once()
    assert status_of(engine, job_id) == "dead"


def test_unregistered_job_name_is_dead(engine: Engine, settings: Settings) -> None:
    job_id = enqueue(engine, "ghost", "ghost_job")
    worker_with(settings, engine, []).run_once()
    assert status_of(engine, job_id) == "dead"


def test_shutdown_releases_the_lease(engine: Engine, settings: Settings) -> None:
    job_id = enqueue(engine, "release", "job")

    def waits(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
        worker._abandon.set()  # the shutdown grace period has ended
        ctx.checkpoint()
        return {}

    worker = worker_with(settings, engine, [handler(waits)])
    worker.run_once()
    assert status_of(engine, job_id) == "running"
    with engine.connect() as conn:
        outcome = conn.execute(
            text("SELECT outcome FROM job_attempts WHERE job_id = CAST(:id AS uuid)"),
            {"id": job_id},
        ).scalar_one()
    assert outcome == "released"


def test_a_worker_that_lost_its_lease_does_not_write(engine: Engine, settings: Settings) -> None:
    job_id = enqueue(engine, "lost", "job")

    def loses_lease(ctx: JobContext, payload: dict[str, Any]) -> dict[str, Any]:
        with engine.begin() as conn:  # another worker takes over the job
            conn.execute(
                text(
                    "UPDATE jobs SET lease_token = gen_random_uuid() WHERE id = CAST(:id AS uuid)"
                ),
                {"id": job_id},
            )
        time.sleep(1.5)  # longer than one heartbeat interval, so the loss is noticed
        ctx.checkpoint()  # raises LeaseLost, so the handler's return value is never recorded
        return {"should_not_be_written": True}

    worker = Worker(settings, engine, Registry([handler(loses_lease)]))
    worker.run_once()
    stored = repo.get_job(engine, "acme", job_id)
    assert stored is not None
    assert stored["status"] == "running"
    assert stored["result"] is None
    with engine.connect() as conn:
        open_attempts = conn.execute(
            text(
                "SELECT count(*) FROM job_attempts WHERE job_id = CAST(:id AS uuid) "
                "AND ended_at IS NULL"
            ),
            {"id": job_id},
        ).scalar_one()
    assert open_attempts == 1  # the losing worker wrote nothing to the attempt row
