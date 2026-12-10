"""Worker process: claim a job, run its handler, record the outcome.

One job per process. A heartbeat thread renews the lease and watches for
cancellation. Every write is fenced by the lease token (repo.finish).
"""

from __future__ import annotations

import os
import random
import signal
import socket
import threading
import time
import uuid
from collections.abc import Callable
from types import FrameType
from typing import Any

from sqlalchemy import Engine

from jobqueue import repo
from jobqueue.backoff import retry_delay
from jobqueue.config import Settings, load_settings
from jobqueue.db import make_engine
from jobqueue.errors import Abandon, Cancelled, LeaseLost, PermanentError, RetryableError
from jobqueue.handlers import JobContext, Registry, build_registry
from jobqueue.logs import log
from jobqueue.version import VERSION

Job = dict[str, Any]
EXIT_HARD_TIMEOUT = 70


class _Heartbeat(threading.Thread):
    """Renews the lease every interval. Sets `lost` or `cancel` when it learns of them."""

    def __init__(self, worker: Worker, job_id: str, token: str) -> None:
        super().__init__(daemon=True, name=f"heartbeat-{job_id[:8]}")
        self._worker = worker
        self._job_id = job_id
        self._token = token
        self._halt = threading.Event()
        self.lost = threading.Event()
        self.cancel = threading.Event()

    def run(self) -> None:
        interval = float(self._worker.settings.heartbeat_seconds)
        while not self._halt.wait(interval):
            try:
                cancel_requested = repo.heartbeat(
                    self._worker.engine,
                    self._job_id,
                    self._token,
                    self._worker.settings.lease_seconds,
                )
                self._worker.touch()
            except Exception as exc:  # a database blip; keep trying until the lease ends
                log("heartbeat_error", job_id=self._job_id, error=str(exc))
                continue
            if cancel_requested is None:
                self.lost.set()
                log("lease_lost", job_id=self._job_id, worker_id=self._worker.worker_id)
                return
            if cancel_requested:
                self.cancel.set()

    def halt(self) -> None:
        self._halt.set()


class Worker:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        registry: Registry,
        worker_id: str | None = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.registry = registry
        self.worker_id = worker_id or str(uuid.uuid4())
        self._host = socket.gethostname()
        self._stop = threading.Event()
        self._abandon = threading.Event()

    def touch(self) -> None:
        repo.register_worker(self.engine, self.worker_id, self._host, VERSION)

    def run_once(self) -> bool:
        """Claim and run at most one job. Returns False when nothing was eligible."""
        job = repo.claim(self.engine, self.worker_id, self.settings.lease_seconds)
        if job is None:
            return False
        self._run_job(job)
        return True

    def run_forever(self) -> None:
        signal.signal(signal.SIGTERM, self._on_sigterm)
        self.touch()
        log("worker_started", worker_id=self.worker_id, version=VERSION)
        while not self._stop.is_set():
            try:
                self.touch()
                claimed = self.run_once()
            except Exception as exc:
                log("loop_error", worker_id=self.worker_id, error=str(exc))
                time.sleep(1.0)
                continue
            if not claimed:
                time.sleep(self.settings.worker_poll_seconds * (0.5 + random.random()))
        log("worker_stopped", worker_id=self.worker_id)

    def _on_sigterm(self, signum: int, frame: FrameType | None) -> None:
        log("shutdown_requested", worker_id=self.worker_id)
        self._stop.set()
        timer = threading.Timer(self.settings.shutdown_grace_seconds, self._abandon.set)
        timer.daemon = True
        timer.start()

    def _checkpoint(self, hb: _Heartbeat, started: float, timeout: int) -> Callable[[], None]:
        def checkpoint() -> None:
            if hb.lost.is_set():
                raise LeaseLost()
            if hb.cancel.is_set():
                raise Cancelled()
            if self._abandon.is_set():
                raise Abandon()
            if time.monotonic() - started > timeout:
                raise RetryableError("soft timeout exceeded")

        return checkpoint

    def _run_job(self, job: Job) -> None:
        job_id = str(job["id"])
        token = str(job["lease_token"])
        attempt = int(job["attempt"])
        max_attempts = int(job["max_attempts"])
        job_type = self.registry.get(str(job["job_name"]))
        timeout = job_type.timeout_seconds if job_type is not None else 60

        hb = _Heartbeat(self, job_id, token)
        hb.start()
        hard = threading.Timer(
            timeout + self.settings.shutdown_grace_seconds, os._exit, args=(EXIT_HARD_TIMEOUT,)
        )
        hard.daemon = True
        hard.start()
        ctx = JobContext(
            job_id=job_id,
            attempt=attempt,
            partner_url=self.settings.partner_url,
            checkpoint=self._checkpoint(hb, time.monotonic(), timeout),
        )
        log("job_started", job_id=job_id, attempt=attempt, worker_id=self.worker_id)
        try:
            if job_type is None:
                raise PermanentError(f"no handler registered for {job['job_name']}")
            result = job_type.handler(ctx, dict(job["payload"]))
            hb.halt()
            hb.join(timeout=5)
            if hb.lost.is_set():
                return
            final = repo.finish(
                self.engine,
                job_id=job_id,
                token=token,
                status="succeeded",
                outcome="succeeded",
                result=result,
            )
            log("job_finished", job_id=job_id, attempt=attempt, status=final)
        except LeaseLost:
            log("handler_stopped_lease_lost", job_id=job_id, attempt=attempt)
        except Cancelled:
            repo.finish(
                self.engine, job_id=job_id, token=token, status="cancelled", outcome="cancelled"
            )
            log("job_cancelled", job_id=job_id, attempt=attempt)
        except Abandon:
            repo.release(self.engine, job_id=job_id, token=token, attempt=attempt)
            log("job_released", job_id=job_id, attempt=attempt)
        except PermanentError as exc:
            repo.finish(
                self.engine,
                job_id=job_id,
                token=token,
                status="dead",
                outcome="permanent_error",
                error=str(exc),
            )
            log("job_dead", job_id=job_id, attempt=attempt, reason="permanent")
        except Exception as exc:
            retry_after = exc.retry_after if isinstance(exc, RetryableError) else None
            if attempt >= max_attempts:
                repo.finish(
                    self.engine,
                    job_id=job_id,
                    token=token,
                    status="dead",
                    outcome="retryable_error",
                    error=str(exc),
                )
                log("job_dead", job_id=job_id, attempt=attempt, reason="attempts_exhausted")
            else:
                delay = retry_delay(attempt, retry_after)
                repo.finish(
                    self.engine,
                    job_id=job_id,
                    token=token,
                    status="queued",
                    outcome="retryable_error",
                    error=str(exc),
                    delay_seconds=delay,
                )
                log("job_retry_scheduled", job_id=job_id, attempt=attempt, delay_seconds=delay)
        finally:
            hb.halt()
            hb.join(timeout=5)
            hard.cancel()


def main() -> None:
    settings = load_settings()
    engine = make_engine(settings.database_url)
    Worker(settings, engine, build_registry(settings)).run_forever()


if __name__ == "__main__":
    main()
