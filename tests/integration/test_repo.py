"""Database-level guarantees: idempotency, claims, fencing, retries, operator actions."""

from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import Engine, text

from jobqueue import repo, stats
from jobqueue.errors import ApiError
from jobqueue.fingerprint import request_fingerprint

WORKER_A = "00000000-0000-0000-0000-00000000000a"
WORKER_B = "00000000-0000-0000-0000-00000000000b"


def submit(
    engine: Engine,
    key: str,
    *,
    name: str = "noop",
    payload: dict[str, Any] | None = None,
    priority: int = 0,
    namespace: str = "acme",
    max_attempts: int = 3,
) -> tuple[dict[str, Any], bool]:
    body: dict[str, Any] = payload if payload is not None else {}
    return repo.submit(
        engine,
        namespace=namespace,
        key=key,
        job_name=name,
        payload=body,
        priority=priority,
        run_at=None,
        max_attempts=max_attempts,
        fingerprint=request_fingerprint(name, body, priority, None),
    )


def outcomes(engine: Engine, job_id: str) -> list[str | None]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT outcome FROM job_attempts WHERE job_id = CAST(:id AS uuid) ORDER BY attempt"
            ),
            {"id": job_id},
        ).all()
    return [row[0] for row in rows]


def test_concurrent_identical_submissions_create_one_job(engine: Engine) -> None:
    def attempt(_: int) -> bool:
        return submit(engine, "same-key")[1]

    with ThreadPoolExecutor(max_workers=16) as pool:
        created = list(pool.map(attempt, range(50)))
    assert created.count(True) == 1
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM jobs")).scalar_one() == 1


def test_claims_are_exclusive_under_contention(engine: Engine) -> None:
    for i in range(200):
        submit(engine, f"job-{i}")

    def drain(worker: str) -> list[str]:
        claimed: list[str] = []
        while True:
            job = repo.claim(engine, worker, lease_seconds=30)
            if job is None:
                return claimed
            claimed.append(str(job["id"]))

    workers = [str(uuid.uuid4()) for _ in range(10)]
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(drain, workers))
    all_ids = [job_id for batch in results for job_id in batch]
    assert len(all_ids) == 200
    assert len(set(all_ids)) == 200


def test_zombie_completion_is_refused_after_reclaim(engine: Engine) -> None:
    job, _ = submit(engine, "zombie")
    first = repo.claim(engine, WORKER_A, lease_seconds=1)
    assert first is not None
    time.sleep(1.3)
    second = repo.claim(engine, WORKER_B, lease_seconds=30)
    assert second is not None and second["attempt"] == 2

    late = repo.finish(
        engine,
        job_id=str(job["id"]),
        token=str(first["lease_token"]),
        status="succeeded",
        outcome="succeeded",
        result={"from": "zombie"},
    )
    assert late is None

    final = repo.finish(
        engine,
        job_id=str(job["id"]),
        token=str(second["lease_token"]),
        status="succeeded",
        outcome="succeeded",
        result={"from": "newer"},
    )
    assert final == "succeeded"
    stored = repo.get_job(engine, "acme", str(job["id"]))
    assert stored is not None and stored["result"] == {"from": "newer"}
    assert outcomes(engine, str(job["id"])) == ["reclaimed", "succeeded"]


def test_poison_pill_reaches_dead_without_a_failure_report(engine: Engine) -> None:
    job, _ = submit(engine, "poison", max_attempts=2)
    job_id = str(job["id"])
    assert repo.claim(engine, WORKER_A, lease_seconds=1) is not None
    time.sleep(1.2)
    assert repo.claim(engine, WORKER_A, lease_seconds=1) is not None
    time.sleep(1.2)
    assert repo.claim(engine, WORKER_B, lease_seconds=30) is None

    stored = repo.get_job(engine, "acme", job_id)
    assert stored is not None
    assert stored["status"] == "dead"
    assert stored["last_error"] == "lease expired with attempts exhausted"
    assert outcomes(engine, job_id) == ["reclaimed", "reclaimed"]


def test_retryable_failure_requeues_then_succeeds(engine: Engine) -> None:
    job, _ = submit(engine, "retry")
    job_id = str(job["id"])
    first = repo.claim(engine, WORKER_A, lease_seconds=30)
    assert first is not None
    status = repo.finish(
        engine,
        job_id=job_id,
        token=str(first["lease_token"]),
        status="queued",
        outcome="retryable_error",
        error="partner returned 503",
        delay_seconds=0,
    )
    assert status == "queued"
    second = repo.claim(engine, WORKER_A, lease_seconds=30)
    assert second is not None and second["attempt"] == 2
    repo.finish(
        engine,
        job_id=job_id,
        token=str(second["lease_token"]),
        status="succeeded",
        outcome="succeeded",
        result={},
    )
    assert outcomes(engine, job_id) == ["retryable_error", "succeeded"]


def test_permanent_failure_dead_then_operator_retry_extends_budget(engine: Engine) -> None:
    job, _ = submit(engine, "permanent", max_attempts=3)
    job_id = str(job["id"])
    claimed = repo.claim(engine, WORKER_A, lease_seconds=30)
    assert claimed is not None
    repo.finish(
        engine,
        job_id=job_id,
        token=str(claimed["lease_token"]),
        status="dead",
        outcome="permanent_error",
        error="invalid address",
    )

    retried = repo.operator_retry(engine, job_id, expected_version=0, budget=3)
    assert retried["status"] == "queued"
    assert retried["max_attempts"] == 6
    assert retried["attempt"] == 1
    assert retried["version"] == 1

    try:
        repo.operator_retry(engine, job_id, expected_version=0, budget=3)
    except ApiError as exc:
        assert exc.code == "version_conflict"
    else:
        raise AssertionError("a stale version must be refused")


def test_cancel_queued_job_is_immediate(engine: Engine) -> None:
    job, _ = submit(engine, "cancel-q")
    cancelled = repo.cancel(engine, str(job["id"]), "acme")
    assert cancelled["status"] == "cancelled"


def test_cancel_running_job_is_seen_at_the_next_heartbeat(engine: Engine) -> None:
    job, _ = submit(engine, "cancel-r")
    job_id = str(job["id"])
    claimed = repo.claim(engine, WORKER_A, lease_seconds=30)
    assert claimed is not None
    repo.cancel(engine, job_id, "acme")
    assert repo.heartbeat(engine, job_id, str(claimed["lease_token"]), 30) is True
    final = repo.finish(
        engine,
        job_id=job_id,
        token=str(claimed["lease_token"]),
        status="succeeded",
        outcome="succeeded",
        result={"late": True},
    )
    assert final == "cancelled"
    assert outcomes(engine, job_id) == ["cancelled"]


def test_release_lets_another_worker_claim_at_once(engine: Engine) -> None:
    job, _ = submit(engine, "release")
    job_id = str(job["id"])
    claimed = repo.claim(engine, WORKER_A, lease_seconds=300)
    assert claimed is not None
    assert repo.release(engine, job_id=job_id, token=str(claimed["lease_token"]), attempt=1)
    again = repo.claim(engine, WORKER_B, lease_seconds=300)
    assert again is not None and again["attempt"] == 2
    assert outcomes(engine, job_id) == ["released", None]


def test_namespaces_are_isolated(engine: Engine) -> None:
    job, _ = submit(engine, "private", namespace="acme")
    assert repo.get_job(engine, "globex", str(job["id"])) is None
    try:
        repo.cancel(engine, str(job["id"]), "globex")
    except ApiError as exc:
        assert exc.code == "job_not_found"
    else:
        raise AssertionError("another namespace must not cancel the job")


def test_purge_removes_old_terminal_jobs_only(engine: Engine) -> None:
    old_success, _ = submit(engine, "old-success")
    old_dead, _ = submit(engine, "old-dead")
    for job, status in ((old_success, "succeeded"), (old_dead, "dead")):
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE jobs SET status = :s, finished_at = now() - interval '40 days' "
                    "WHERE id = CAST(:id AS uuid)"
                ),
                {"s": status, "id": str(job["id"])},
            )
    deleted = repo.purge_terminal(engine, days=30)
    assert deleted == 1
    assert repo.get_job(engine, "acme", str(old_success["id"])) is None
    assert repo.get_job(engine, "acme", str(old_dead["id"])) is not None


def test_stats_agree_with_the_database(engine: Engine) -> None:
    done, _ = submit(engine, "s-done")
    dead, _ = submit(engine, "s-dead", max_attempts=1)
    submit(engine, "s-queued")
    claimed = repo.claim(engine, WORKER_A, lease_seconds=30)
    assert claimed is not None
    repo.finish(
        engine,
        job_id=str(claimed["id"]),
        token=str(claimed["lease_token"]),
        status="succeeded",
        outcome="succeeded",
        result={},
    )
    claimed_dead = repo.claim(engine, WORKER_A, lease_seconds=30)
    assert claimed_dead is not None
    repo.finish(
        engine,
        job_id=str(claimed_dead["id"]),
        token=str(claimed_dead["lease_token"]),
        status="dead",
        outcome="permanent_error",
        error="boom",
    )
    stats.clear_cache()
    body = stats.get_stats(engine, "acme", admin=False)
    assert body["counts"]["succeeded"] == 1
    assert body["counts"]["dead"] == 1
    assert body["counts"]["queued"] == 1
    assert body["dead"] == 1
    assert done["id"] != dead["id"]
