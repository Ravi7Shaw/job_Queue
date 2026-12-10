"""Mock partner. Records every call it receives, so tests can check effects.

Modes:
  idempotent     honours the Idempotency-Key header: a second call with the same key
                 is recorded but not applied.
  nonidempotent  ignores the key: every call is applied.

Failure injection (all optional, rates between 0 and 1):
  PARTNER_FAIL_RATE   answer 503 without applying (the call did not happen).
  PARTNER_DROP_RATE   apply, then answer 500 (the call happened, the answer was lost).
  PARTNER_LATENCY_MS  delay before answering.
"""

from __future__ import annotations

import os
import random
import sqlite3
import threading
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse


class Ledger:
    def __init__(self, path: str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS receipts ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " idem_key TEXT NOT NULL,"
            " job_id TEXT NOT NULL,"
            " mode TEXT NOT NULL,"
            " applied INTEGER NOT NULL,"
            " received_at TEXT NOT NULL)"
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS receipts_key ON receipts (idem_key)")

    def record(self, idem_key: str, job_id: str, mode: str) -> tuple[int, bool]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                applied = True
                if mode == "idempotent":
                    prior = self._conn.execute(
                        "SELECT 1 FROM receipts WHERE idem_key = ? AND applied = 1", (idem_key,)
                    ).fetchone()
                    applied = prior is None
                cursor = self._conn.execute(
                    "INSERT INTO receipts (idem_key, job_id, mode, applied, received_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        idem_key,
                        job_id,
                        mode,
                        1 if applied else 0,
                        datetime.now(UTC).isoformat(),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            return int(cursor.lastrowid or 0), applied

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, idem_key, job_id, mode, applied, received_at FROM receipts ORDER BY id"
            ).fetchall()
        return [
            {
                "id": r[0],
                "idem_key": r[1],
                "job_id": r[2],
                "mode": r[3],
                "applied": bool(r[4]),
                "received_at": r[5],
            }
            for r in rows
        ]

    def reset(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM receipts")


def create_partner_app() -> FastAPI:
    ledger = Ledger(os.environ.get("PARTNER_DB", "partner.sqlite3"))
    mode = os.environ.get("PARTNER_MODE", "idempotent")
    fail_rate = float(os.environ.get("PARTNER_FAIL_RATE", "0"))
    drop_rate = float(os.environ.get("PARTNER_DROP_RATE", "0"))
    latency_ms = float(os.environ.get("PARTNER_LATENCY_MS", "0"))
    allow_reset = os.environ.get("PARTNER_ALLOW_RESET") == "1"
    rng = random.Random()

    app = FastAPI(title="Mock partner")

    @app.post("/calls")
    def call(
        body: dict[str, Any],
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        if not idempotency_key:
            return JSONResponse(status_code=400, content={"error": "missing Idempotency-Key"})
        if latency_ms > 0:
            time.sleep(latency_ms / 1000.0)
        if rng.random() < fail_rate:
            return JSONResponse(status_code=503, content={"error": "unavailable"})
        receipt_id, applied = ledger.record(idempotency_key, str(body.get("job_id", "")), mode)
        if rng.random() < drop_rate:
            return JSONResponse(status_code=500, content={"error": "response lost"})
        return JSONResponse(content={"receipt_id": receipt_id, "applied": applied})

    @app.get("/receipts")
    def receipts() -> JSONResponse:
        return JSONResponse(content=ledger.all())

    @app.post("/reset")
    def reset() -> JSONResponse:
        if not allow_reset:
            return JSONResponse(status_code=404, content={"error": "not found"})
        ledger.reset()
        return JSONResponse(content={"reset": True})

    return app
