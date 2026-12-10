"""Retry delay: full jitter with a cap, honouring Retry-After."""

from __future__ import annotations

import random

BASE_SECONDS = 2.0
CAP_SECONDS = 3600.0
MAX_RETRY_AFTER_SECONDS = 24 * 3600


def backoff_ceiling(attempt: int) -> float:
    """Upper bound for the delay after the given attempt (1-based)."""
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    return min(CAP_SECONDS, BASE_SECONDS * float(1 << (attempt - 1)))


def retry_delay(attempt: int, retry_after: int | None, rng: random.Random | None = None) -> int:
    """Whole seconds to wait before the next attempt."""
    source = rng if rng is not None else random.Random()
    delay = source.uniform(0.0, backoff_ceiling(attempt))
    if retry_after is not None:
        delay = max(delay, float(retry_after))
    return min(int(delay), MAX_RETRY_AFTER_SECONDS)
