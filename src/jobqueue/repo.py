"""All SQL that reads or changes job state.

Every change that a worker makes is one statement that checks the lease token
it holds (fencing). Claims use FOR UPDATE SKIP LOCKED. Time comes from the
database clock (now()), never from the application.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

from jobqueue.errors import ApiError

Job = dict[str, Any]

# --- Submission ------------------------------------------------------------

SUBMIT_SQL = text(
    """
    INSERT INTO jobs (namespace, idempotency_key, request_fingerprint, job_name, payload,
                      priority, run_at, status, attempt, max_attempts, version)
    VALUES (:ns, :key, :fp, :name, CAST(:payload AS jsonb), :priority,
            COALESCE(CAST(:run_at AS timestamptz), now()), 'queued', 0, :max_attempts, 0)
    ON CONFLICT (namespace, idempotency_key) DO NOTHING
    RETURNING *
    """
)

SELECT_BY_KEY_SQL = text("SELECT * FROM jobs WHERE namespace = :ns AND idempotency_key = :key")

GET_JOB_SQL = text(
    """
    SELECT * FROM jobs
    WHERE id = CAST(:id AS uuid) AND (CAST(:ns AS text) IS NULL OR namespace = :ns)
    """
)

# --- Claiming --------------------------------------------------------------

# Step 1 of a claim: an expired lease with no attempts left becomes dead.
# Without this, a job that kills its worker on every attempt would be reclaimed forever.
RETIRE_EXHAUSTED_SQL = text(
    """
    WITH dead AS (
      UPDATE jobs
      SET status = 'dead', lease_token = NULL, lease_expires_at = NULL,
          last_error = 'lease expired with attempts exhausted',
          finished_at = now(), updated_at = now()
      WHERE status = 'running' AND lease_expires_at < now() AND attempt >= max_attempts
      RETURNING id, attempt
    )
    UPDATE job_attempts a
    SET ended_at = now(), outcome = 'reclaimed'
    FROM dead d
    WHERE a.job_id = d.id AND a.attempt = d.attempt AND a.ended_at IS NULL
    """
)

# Step 2 of a claim: take the next eligible job, close the previous attempt if its
# lease expired, and write the new attempt row. One statement, one transaction.
CLAIM_SQL = text(
    """
    WITH picked AS (
      SELECT id, attempt AS old_attempt, status AS old_status
      FROM jobs
      WHERE (status = 'queued' AND run_at <= now())
         OR (status = 'running' AND lease_expires_at < now() AND attempt < max_attempts)
      ORDER BY priority DESC, run_at, id
      LIMIT 1
      FOR UPDATE SKIP LOCKED
    ),
    closed AS (
      UPDATE job_attempts a
      SET ended_at = now(), outcome = 'reclaimed'
      FROM picked p
      WHERE p.old_status = 'running' AND a.job_id = p.id
        AND a.attempt = p.old_attempt AND a.ended_at IS NULL
      RETURNING a.job_id
    ),
    upd AS (
      UPDATE jobs j
      SET status = 'running', attempt = j.attempt + 1, lease_token = gen_random_uuid(),
          lease_expires_at = now() + make_interval(secs => :lease),
          worker_id = CAST(:worker_id AS uuid), updated_at = now()
      FROM picked p
      WHERE j.id = p.id
      RETURNING j.*
    ),
    ins AS (
      INSERT INTO job_attempts (job_id, attempt, worker_id, started_at)
      SELECT id, attempt, worker_id, now() FROM upd
      RETURNING job_id
    )
    SELECT * FROM upd
    """
)

HEARTBEAT_SQL = text(
    """
    UPDATE jobs
    SET lease_expires_at = now() + make_interval(secs => :lease), updated_at = now()
    WHERE id = CAST(:id AS uuid) AND lease_token = CAST(:token AS uuid) AND status = 'running'
    RETURNING cancel_requested
    """
)

# Finish a running attempt: success, retry (status queued), dead, or release.
# If cancel was requested, any finish becomes cancelled. Fenced by lease token.
FINISH_SQL = text(
    """
    WITH j AS (
      UPDATE jobs
      SET status = CASE WHEN cancel_requested THEN 'cancelled' ELSE CAST(:status AS text) END,
          result = CAST(:result AS jsonb),
          last_error = COALESCE(CAST(:error AS text), last_error),
          run_at = CASE WHEN CAST(:delay AS integer) IS NULL THEN run_at
                        ELSE now() + make_interval(secs => CAST(:delay AS integer)) END,
          finished_at = CASE WHEN cancel_requested OR CAST(:status AS text) <> 'queued'
                             THEN now() ELSE NULL END,
          lease_token = NULL, lease_expires_at = NULL, updated_at = now()
      WHERE id = CAST(:id AS uuid) AND lease_token = CAST(:token AS uuid) AND status = 'running'
      RETURNING id, attempt, status
    )
    UPDATE job_attempts a
    SET ended_at = now(),
        outcome = CASE WHEN j.status = 'cancelled' THEN 'cancelled' ELSE CAST(:outcome AS text) END,
        error = CAST(:error AS text)
    FROM j
    WHERE a.job_id = CAST(:id AS uuid) AND a.attempt = j.attempt AND a.ended_at IS NULL
    RETURNING j.status
    """
)

RELEASE_SQL = text(
    """
    WITH a AS (
      UPDATE job_attempts
      SET ended_at = now(), outcome = 'released'
      WHERE job_id = CAST(:id AS uuid) AND attempt = :attempt AND ended_at IS NULL
      RETURNING job_id
    )
    UPDATE jobs
    SET lease_expires_at = now(), updated_at = now()
    WHERE id = CAST(:id AS uuid) AND lease_token = CAST(:token AS uuid) AND status = 'running'
    RETURNING id
    """
)

# --- Operator actions ------------------------------------------------------

OP_RETRY_SQL = text(
    """
    UPDATE jobs
    SET status = 'queued', max_attempts = max_attempts + :budget, run_at = now(),
        finished_at = NULL, last_error = NULL, cancel_requested = false,
        version = version + 1, updated_at = now()
    WHERE id = CAST(:id AS uuid) AND status = 'dead' AND version = :expected
    RETURNING *
    """
)

CANCEL_QUEUED_SQL = text(
    """
    UPDATE jobs
    SET status = 'cancelled', finished_at = now(), updated_at = now()
    WHERE id = CAST(:id AS uuid) AND status = 'queued'
      AND (CAST(:ns AS text) IS NULL OR namespace = :ns)
    RETURNING *
    """
)

CANCEL_RUNNING_SQL = text(
    """
    UPDATE jobs
    SET cancel_requested = true, updated_at = now()
    WHERE id = CAST(:id AS uuid) AND status = 'running'
      AND (CAST(:ns AS text) IS NULL OR namespace = :ns)
    RETURNING *
    """
)

# --- Workers ---------------------------------------------------------------

REGISTER_WORKER_SQL = text(
    """
    INSERT INTO workers (id, host, version, started_at, last_seen_at)
    VALUES (CAST(:id AS uuid), :host, :version, now(), now())
    ON CONFLICT (id) DO UPDATE SET last_seen_at = now()
    """
)

# --- Purge -----------------------------------------------------------------

PURGE_SQL = text(
    """
    WITH victims AS (
      SELECT id FROM jobs
      WHERE status IN ('succeeded', 'cancelled')
        AND finished_at < now() - make_interval(days => :days)
      LIMIT :batch
    )
    DELETE FROM jobs WHERE id IN (SELECT id FROM victims)
    RETURNING id
    """
)


def _as_job(row: Any) -> Job:
    return dict(row._mapping)


def submit(
    engine: Engine,
    *,
    namespace: str,
    key: str,
    job_name: str,
    payload: dict[str, Any],
    priority: int,
    run_at: datetime | None,
    max_attempts: int,
    fingerprint: bytes,
) -> tuple[Job, bool]:
    """Insert a job, or return the existing job for this key. Second item: created."""
    with engine.begin() as conn:
        row = conn.execute(
            SUBMIT_SQL,
            {
                "ns": namespace,
                "key": key,
                "fp": fingerprint,
                "name": job_name,
                "payload": json.dumps(payload),
                "priority": priority,
                "run_at": run_at,
                "max_attempts": max_attempts,
            },
        ).first()
        if row is not None:
            return _as_job(row), True
        existing = conn.execute(SELECT_BY_KEY_SQL, {"ns": namespace, "key": key}).one()
        return _as_job(existing), False


def get_job(engine: Engine, namespace: str | None, job_id: str) -> Job | None:
    try:
        uuid.UUID(job_id)
    except ValueError:
        return None
    with engine.connect() as conn:
        row = conn.execute(GET_JOB_SQL, {"id": job_id, "ns": namespace}).first()
    return None if row is None else _as_job(row)


def claim(engine: Engine, worker_id: str, lease_seconds: int) -> Job | None:
    with engine.begin() as conn:
        conn.execute(RETIRE_EXHAUSTED_SQL)
        row = conn.execute(CLAIM_SQL, {"worker_id": worker_id, "lease": lease_seconds}).first()
    return None if row is None else _as_job(row)


def heartbeat(engine: Engine, job_id: str, token: str, lease_seconds: int) -> bool | None:
    """Renew the lease. Returns cancel_requested, or None if the lease is lost."""
    with engine.begin() as conn:
        row = conn.execute(
            HEARTBEAT_SQL, {"id": job_id, "token": token, "lease": lease_seconds}
        ).first()
    return None if row is None else bool(row[0])


def finish(
    engine: Engine,
    *,
    job_id: str,
    token: str,
    status: str,
    outcome: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
    delay_seconds: int | None = None,
) -> str | None:
    """Record the end of an attempt. Returns the final status, or None if fenced out."""
    with engine.begin() as conn:
        row = conn.execute(
            FINISH_SQL,
            {
                "id": job_id,
                "token": token,
                "status": status,
                "outcome": outcome,
                "result": None if result is None else json.dumps(result),
                "error": None if error is None else error[:2048],
                "delay": delay_seconds,
            },
        ).first()
    return None if row is None else str(row[0])


def release(engine: Engine, *, job_id: str, token: str, attempt: int) -> bool:
    """Give up the lease at shutdown so another worker can reclaim at once."""
    with engine.begin() as conn:
        row = conn.execute(RELEASE_SQL, {"id": job_id, "token": token, "attempt": attempt}).first()
    return row is not None


def operator_retry(engine: Engine, job_id: str, expected_version: int, budget: int) -> Job:
    with engine.begin() as conn:
        row = conn.execute(
            OP_RETRY_SQL, {"id": job_id, "budget": budget, "expected": expected_version}
        ).first()
        if row is not None:
            return _as_job(row)
        current = conn.execute(GET_JOB_SQL, {"id": job_id, "ns": None}).first()
    if current is None:
        raise ApiError(404, "job_not_found", "No such job.")
    job = _as_job(current)
    # A stale version is reported first: the caller must read the job again anyway.
    if job["version"] != expected_version:
        raise ApiError(409, "version_conflict", "The job changed. Read it again and retry.")
    raise ApiError(409, "invalid_state", "Only dead jobs can be retried.")


def cancel(engine: Engine, job_id: str, namespace: str | None) -> Job:
    params = {"id": job_id, "ns": namespace}
    with engine.begin() as conn:
        row = conn.execute(CANCEL_QUEUED_SQL, params).first()
        if row is None:
            row = conn.execute(CANCEL_RUNNING_SQL, params).first()
        if row is None:
            current = conn.execute(GET_JOB_SQL, params).first()
            if current is None:
                raise ApiError(404, "job_not_found", "No such job.")
            raise ApiError(409, "invalid_state", "This job can no longer be cancelled.")
    return _as_job(row)


def register_worker(engine: Engine, worker_id: str, host: str, version: str) -> None:
    with engine.begin() as conn:
        conn.execute(REGISTER_WORKER_SQL, {"id": worker_id, "host": host, "version": version})


def purge_terminal(engine: Engine, days: int = 30, batch: int = 1000) -> int:
    """Delete succeeded and cancelled jobs older than the retention period."""
    total = 0
    while True:
        with engine.begin() as conn:
            deleted = len(conn.execute(PURGE_SQL, {"days": days, "batch": batch}).fetchall())
        total += deleted
        if deleted < batch:
            return total
