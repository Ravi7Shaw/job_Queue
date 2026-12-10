from jobqueue import states


def test_terminal_states_have_no_outgoing_transitions() -> None:
    for source, _target in states.ALLOWED:
        assert source not in states.TERMINAL


def test_only_the_documented_transitions_exist() -> None:
    assert states.ALLOWED == frozenset(
        {
            ("queued", "running"),
            ("running", "succeeded"),
            ("running", "queued"),
            ("running", "dead"),
            ("running", "running"),
            ("running", "cancelled"),
            ("queued", "cancelled"),
            ("dead", "queued"),
        }
    )


def test_is_allowed_rejects_skips() -> None:
    assert states.is_allowed("queued", "running")
    assert not states.is_allowed("queued", "succeeded")
    assert not states.is_allowed("succeeded", "queued")
