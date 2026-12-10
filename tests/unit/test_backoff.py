import random

import pytest

from jobqueue.backoff import MAX_RETRY_AFTER_SECONDS, backoff_ceiling, retry_delay


def test_ceiling_doubles_then_caps() -> None:
    assert backoff_ceiling(1) == 2.0
    assert backoff_ceiling(2) == 4.0
    assert backoff_ceiling(3) == 8.0
    assert backoff_ceiling(30) == 3600.0


def test_ceiling_rejects_attempt_zero() -> None:
    with pytest.raises(ValueError):
        backoff_ceiling(0)


def test_delay_is_within_the_jitter_window() -> None:
    rng = random.Random(7)
    for attempt in range(1, 12):
        for _ in range(50):
            delay = retry_delay(attempt, None, rng)
            assert 0 <= delay <= backoff_ceiling(attempt)


def test_retry_after_is_honoured_as_a_floor() -> None:
    assert retry_delay(1, retry_after=120, rng=random.Random(1)) >= 120


def test_retry_after_is_capped_at_one_day() -> None:
    assert retry_delay(1, retry_after=10**9, rng=random.Random(1)) == MAX_RETRY_AFTER_SECONDS
