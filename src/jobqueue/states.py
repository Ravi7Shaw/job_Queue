"""Job states and the transitions the design allows (see DESIGN section 7.1)."""

from __future__ import annotations

from typing import Final

QUEUED: Final = "queued"
RUNNING: Final = "running"
SUCCEEDED: Final = "succeeded"
DEAD: Final = "dead"
CANCELLED: Final = "cancelled"

ALL_STATES: Final = frozenset({QUEUED, RUNNING, SUCCEEDED, DEAD, CANCELLED})
TERMINAL: Final = frozenset({SUCCEEDED, CANCELLED})

# Every (from, to) pair that the repository is allowed to produce.
ALLOWED: Final = frozenset(
    {
        (QUEUED, RUNNING),
        (RUNNING, SUCCEEDED),
        (RUNNING, QUEUED),
        (RUNNING, DEAD),
        (RUNNING, RUNNING),
        (RUNNING, CANCELLED),
        (QUEUED, CANCELLED),
        (DEAD, QUEUED),
    }
)


def is_allowed(source: str, target: str) -> bool:
    return (source, target) in ALLOWED
