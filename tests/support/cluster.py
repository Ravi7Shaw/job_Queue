"""Process-level chaos harness.

Runs real worker processes against a real partner server. Workers are killed
with SIGKILL at random moments, including in the middle of partner calls. When
the queue drains, the partner's own receipt ledger and the database are checked
against the guarantees in DESIGN section 12.
"""

from __future__ import annotations

import json
import os
import random
import signal
import socket
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from jobqueue import auth
from jobqueue.api import create_app
from jobqueue.config import Settings
from jobqueue.handlers import build_registry
from tests.conftest import ADMIN_KEY

TERMINAL = ("succeeded", "dead", "cancelled")
FAILED_OUTCOMES = ("retryable_error", "permanent_error", "reclaimed", "released", "lease_lost")


@dataclass
class ChaosConfig:
    jobs: int = 150
    workers: int = 3
    chaos_seconds: float = 12.0
    kill_probability: float = 0.7
    partner_mode: str = "idempotent"
    partner_fail_rate: float = 0.1
    partner_drop_rate: float = 0.1
    partner_latency_ms: float = 150.0
    lease_seconds: int = 2
    heartbeat_seconds: float = 0.5
    drain_timeout_seconds: float = 240.0
    seed: int = 1


@dataclass
class ChaosReport:
    config: dict[str, Any]
    kills: int = 0
    job_statuses: dict[str, int] = field(default_factory=dict)
    receipts_total: int = 0
    applied_total: int = 0
    duplicate_effects: int = 0
    duplicate_jobs: int = 0
    violations: list[str] = field(default_factory=list)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for(url: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=1.0).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"{url} did not become ready")


def start_partner(port: int, db_path: Path, cfg: ChaosConfig) -> subprocess.Popen[bytes]:
    env = {
        **os.environ,
        "PARTNER_DB": str(db_path),
        "PARTNER_MODE": cfg.partner_mode,
        "PARTNER_FAIL_RATE": str(cfg.partner_fail_rate),
        "PARTNER_DROP_RATE": str(cfg.partner_drop_rate),
        "PARTNER_LATENCY_MS": str(cfg.partner_latency_ms),
        "PARTNER_ALLOW_RESET": "1",
    }
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "jobqueue.partner:create_partner_app",
            "--factory",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env=env,
    )


def start_worker(
    database_url: str, partner_url: str, cfg: ChaosConfig, log_path: Path
) -> subprocess.Popen[bytes]:
    env = {
        **os.environ,
        "DATABASE_URL": database_url,
        "PARTNER_URL": partner_url,
        "LEASE_SECONDS": str(cfg.lease_seconds),
        "HEARTBEAT_SECONDS": str(cfg.heartbeat_seconds),
        "WORKER_POLL_SECONDS": "0.1",
        "SHUTDOWN_GRACE_SECONDS": "2",
    }
    log_file = log_path.open("ab")
    return subprocess.Popen(
        [sys.executable, "-m", "jobqueue.worker"],
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )


def submit_jobs(engine: Engine, database_url: str, count: int) -> list[str]:
    settings = Settings(
        database_url=database_url,
        admin_key=ADMIN_KEY,
        lease_seconds=2,
        heartbeat_seconds=1,
        shutdown_grace_seconds=1,
        worker_poll_seconds=0.1,
        partner_url="http://unused",
        enable_test_handlers=False,
    )
    _, secret = auth.create_key(engine, "chaos")
    client = TestClient(
        create_app(settings=settings, engine=engine, registry=build_registry(settings))
    )
    ids: list[str] = []
    for i in range(count):
        response = client.post(
            "/jobs",
            json={
                "job_name": "send_email",
                "payload": {"to": f"user{i}@example.com", "template": "welcome"},
            },
            headers={"X-API-Key": secret, "Idempotency-Key": f"job-{i}"},
        )
        if response.status_code != 201:
            raise RuntimeError(f"submit failed: {response.status_code} {response.text}")
        ids.append(str(response.json()["id"]))
    return ids


def non_terminal(engine: Engine) -> int:
    with engine.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM jobs WHERE status IN ('queued', 'running')")
            ).scalar_one()
        )


def run_chaos(engine: Engine, database_url: str, cfg: ChaosConfig, out_dir: Path) -> ChaosReport:
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(cfg.seed)
    report = ChaosReport(config=asdict(cfg))

    with engine.begin() as conn:
        conn.execute(
            text("TRUNCATE jobs, job_attempts, workers, api_keys RESTART IDENTITY CASCADE")
        )

    port = free_port()
    partner_url = f"http://127.0.0.1:{port}"
    partner = start_partner(port, out_dir / "partner.sqlite3", cfg)
    wait_for(f"{partner_url}/receipts")
    job_ids = submit_jobs(engine, database_url, cfg.jobs)

    counter = {"n": 0}

    def spawn() -> subprocess.Popen[bytes]:
        counter["n"] += 1
        return start_worker(database_url, partner_url, cfg, out_dir / f"worker-{counter['n']}.log")

    workers = [spawn() for _ in range(cfg.workers)]

    # Chaos phase: kill workers at random moments, replace them.
    deadline = time.monotonic() + cfg.chaos_seconds
    while time.monotonic() < deadline:
        time.sleep(0.6)
        alive = [w for w in workers if w.poll() is None]
        if alive and rng.random() < cfg.kill_probability:
            victim = rng.choice(alive)
            victim.send_signal(signal.SIGKILL)
            victim.wait()
            report.kills += 1
        for index, worker in enumerate(workers):
            if worker.poll() is not None:
                workers[index] = spawn()

    # Drain phase: no more kills; wait for every job to reach a terminal state.
    drain_deadline = time.monotonic() + cfg.drain_timeout_seconds
    while non_terminal(engine) > 0 and time.monotonic() < drain_deadline:
        time.sleep(0.5)
        for index, worker in enumerate(workers):
            if worker.poll() is not None:
                workers[index] = spawn()

    for worker in workers:
        if worker.poll() is None:
            worker.send_signal(signal.SIGTERM)
    for worker in workers:
        try:
            worker.wait(timeout=10)
        except subprocess.TimeoutExpired:
            worker.kill()

    receipts = httpx.get(f"{partner_url}/receipts", timeout=10).json()
    partner.terminate()
    partner.wait(timeout=10)

    _check(engine, job_ids, receipts, cfg, report)
    (out_dir / "report.json").write_text(json.dumps(asdict(report), indent=2, default=str))
    return report


def _check(
    engine: Engine,
    job_ids: list[str],
    receipts: list[dict[str, Any]],
    cfg: ChaosConfig,
    report: ChaosReport,
) -> None:
    with engine.connect() as conn:
        jobs = {str(r.id): str(r.status) for r in conn.execute(text("SELECT id, status FROM jobs"))}
        attempts: dict[str, list[tuple[int, str | None]]] = defaultdict(list)
        for row in conn.execute(
            text("SELECT job_id, attempt, outcome FROM job_attempts ORDER BY attempt")
        ):
            attempts[str(row.job_id)].append((int(row.attempt), row.outcome))
        attempt_counter: dict[str, int] = {}
        for row in conn.execute(text("SELECT id, attempt FROM jobs")):
            attempt_counter[str(row.id)] = int(row.attempt)

    report.job_statuses = dict(Counter(jobs.values()))
    report.receipts_total = len(receipts)
    report.applied_total = sum(1 for r in receipts if r["applied"])

    applied: dict[str, int] = defaultdict(int)
    for receipt in receipts:
        if receipt["applied"]:
            applied[str(receipt["job_id"])] += 1

    unknown = set(applied) - set(job_ids)
    if unknown:
        report.violations.append(f"receipts for unknown jobs: {len(unknown)}")

    for job_id in job_ids:
        status = jobs.get(job_id)
        if status not in TERMINAL:
            report.violations.append(f"job {job_id} not terminal: {status}")
            continue
        effects = applied.get(job_id, 0)
        if status == "succeeded" and effects < 1:
            report.violations.append(f"job {job_id} succeeded without a partner receipt")
        if cfg.partner_mode == "idempotent" and effects > 1:
            report.violations.append(f"job {job_id} applied {effects} times in idempotent mode")
        if effects > 1:
            report.duplicate_jobs += 1
            report.duplicate_effects += effects - 1
            failed = sum(1 for _, outcome in attempts[job_id] if outcome in FAILED_OUTCOMES)
            if effects - 1 > failed:
                report.violations.append(
                    f"job {job_id}: {effects - 1} duplicate effects, {failed} failed attempts"
                )
        succeeded_attempts = sum(1 for _, outcome in attempts[job_id] if outcome == "succeeded")
        if succeeded_attempts > 1:
            report.violations.append(f"job {job_id} has {succeeded_attempts} successful attempts")
        numbers = [n for n, _ in attempts[job_id]]
        if numbers != list(range(1, len(numbers) + 1)) or numbers[-1:] != [attempt_counter[job_id]]:
            report.violations.append(f"job {job_id} attempt audit is not contiguous: {numbers}")
