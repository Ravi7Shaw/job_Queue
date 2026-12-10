"""Request fingerprint used to detect reuse of an idempotency key."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any


def request_fingerprint(
    job_name: str, payload: dict[str, Any], priority: int, run_at: datetime | None
) -> bytes:
    """SHA-256 over canonical JSON of the fields that define the request."""
    run_at_text = None if run_at is None else run_at.astimezone(UTC).isoformat()
    canonical = json.dumps(
        {"job_name": job_name, "payload": payload, "priority": priority, "run_at": run_at_text},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).digest()
