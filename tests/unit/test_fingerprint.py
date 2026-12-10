from datetime import UTC, datetime, timedelta, timezone

from jobqueue.fingerprint import request_fingerprint

WHEN = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def test_same_request_same_fingerprint() -> None:
    a = request_fingerprint("send_email", {"to": "a", "n": 1}, 0, WHEN)
    b = request_fingerprint("send_email", {"n": 1, "to": "a"}, 0, WHEN)
    assert a == b


def test_each_field_changes_the_fingerprint() -> None:
    base = request_fingerprint("send_email", {"to": "a"}, 0, WHEN)
    assert base != request_fingerprint("resize_image", {"to": "a"}, 0, WHEN)
    assert base != request_fingerprint("send_email", {"to": "b"}, 0, WHEN)
    assert base != request_fingerprint("send_email", {"to": "a"}, 1, WHEN)
    assert base != request_fingerprint("send_email", {"to": "a"}, 0, None)


def test_same_instant_in_another_timezone_is_the_same_request() -> None:
    local = WHEN.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert request_fingerprint("n", {}, 0, WHEN) == request_fingerprint("n", {}, 0, local)
