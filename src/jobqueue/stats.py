"""Health and counts for operators and clients. Cached for a few seconds."""

from __future__ import annotations

import threading
import time
from typing import Any

from sqlalchemy import Engine, text

from jobqueue.states import ALL_STATES

CACHE_SECONDS = 5.0
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_lock = threading.Lock()

COUNTS_SQL = text(
    """
    SELECT status, count(*) AS n,
           EXTRACT(EPOCH FROM now() - min(run_at) FILTER (
             WHERE status = 'queued' AND run_at <= now())) AS oldest_runnable_age
    FROM jobs
    WHERE CAST(:ns AS text) IS NULL OR namespace = :ns
    GROUP BY status
    """
)

ADMIN_SQL = text(
    """
    SELECT
      (SELECT count(*) FROM workers WHERE last_seen_at > now() - interval '30 seconds')
        AS live_workers,
      (SELECT count(*) FROM jobs WHERE status = 'running' AND lease_expires_at < now())
        AS expired_leases,
      (SELECT count(*) FROM jobs WHERE status = 'succeeded'
         AND finished_at > now() - interval '5 minutes') AS completed_5m,
      (SELECT count(*) FROM jobs WHERE status = 'dead'
         AND finished_at > now() - interval '5 minutes') AS dead_5m,
      (SELECT count(*) FROM jobs WHERE status IN ('succeeded', 'cancelled')
         AND finished_at < now() - interval '30 days') AS purge_backlog
    """
)

BANDS_SQL = text(
    """
    SELECT priority, EXTRACT(EPOCH FROM now() - min(run_at)) AS oldest_age
    FROM jobs
    WHERE status = 'queued' AND run_at <= now()
    GROUP BY priority
    ORDER BY priority DESC
    LIMIT 20
    """
)


def _compute(engine: Engine, namespace: str | None, admin: bool) -> dict[str, Any]:
    counts: dict[str, int] = {}
    oldest_queued_age: float | None = None
    with engine.connect() as conn:
        for row in conn.execute(COUNTS_SQL, {"ns": namespace}):
            counts[str(row.status)] = int(row.n)
            if row.oldest_runnable_age is not None:
                oldest_queued_age = float(row.oldest_runnable_age)
        body: dict[str, Any] = {
            "counts": {s: counts.get(s, 0) for s in ALL_STATES},
            "oldest_runnable_age_seconds": oldest_queued_age,
            "dead": counts.get("dead", 0),
        }
        if admin:
            system = conn.execute(ADMIN_SQL).mappings().one()
            bands = conn.execute(BANDS_SQL).mappings().all()
            body["system"] = {
                "live_workers": int(system["live_workers"]),
                "expired_leases": int(system["expired_leases"]),
                "completed_last_5m": int(system["completed_5m"]),
                "dead_last_5m": int(system["dead_5m"]),
                "purge_backlog": int(system["purge_backlog"]),
                "oldest_runnable_age_by_priority": {
                    str(b["priority"]): float(b["oldest_age"]) for b in bands
                },
            }
    return body


def get_stats(engine: Engine, namespace: str | None, admin: bool) -> dict[str, Any]:
    key = f"{'admin' if admin else 'client'}:{namespace}"
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
        if cached is not None and now - cached[0] < CACHE_SECONDS:
            return cached[1]
    body = _compute(engine, namespace, admin)
    with _lock:
        _cache[key] = (now, body)
    return body


def clear_cache() -> None:
    with _lock:
        _cache.clear()
