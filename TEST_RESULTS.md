# Test results

Measured on the authoring machine: Python 3.12.3, PostgreSQL 16.16 (Ubuntu package).
Not yet measured: Python 3.11, PostgreSQL 15, the Docker image and `docker compose up`
(the CI workflow runs the first two; the image build runs in CI as well).

| Check | Result |
|---|---|
| `ruff check` and `ruff format --check` (src, tests) | clean |
| `mypy` (strict, 32 files) | no issues |
| `scripts/check_no_suppressions.py` | no suppression comments |
| Unit and integration tests (`tests/unit`, `tests/integration`) | 41 passed |
| Chaos tests (`tests/chaos/test_chaos.py`, 2 modes) | 2 passed, about 46 s |
| Soak, 800 jobs, idempotent partner, 4 workers | 800 succeeded, 106 kills, 0 duplicate effects, 0 violations |
| Soak, 800 jobs, non-idempotent partner, 4 workers | 798 succeeded, 2 dead, 106 kills, 102 duplicate effects across 91 jobs, 0 violations |
| Live API (uvicorn, factory as in the Dockerfile) | 201 new, 200 replay, 409 conflict, 422 missing key, 401 no key, stats for client and admin |

## What the chaos and soak checks verify

Each run kills workers with SIGKILL at random moments, including during partner calls. After
the queue drains, the partner's receipt ledger and the database are checked for:

- every accepted job is terminal (no loss);
- every succeeded job has at least one partner receipt;
- in idempotent mode, no job has more than one applied receipt;
- in every mode, each extra applied receipt follows at least one failed or abandoned attempt;
- at most one successful attempt per job;
- attempt numbers are contiguous from 1 with no gaps.

The duplicate-effects figure for the non-idempotent mode is the expected behaviour of
at-least-once delivery with a partner that ignores keys. It is reported, not hidden.

## Notes from the runs

- Dead jobs in the non-idempotent soak had not had their partner receipts checked. See
  LIMITATIONS, item 2.
- The first chaos run failed at startup: the heartbeat setting did not accept fractional seconds.
  That is fixed, and the chaos tests have passed since.
