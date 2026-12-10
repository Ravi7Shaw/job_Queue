# Job Queue Service

Background jobs on PostgreSQL. Clients submit named jobs. Workers run them, retry
failures with backoff, and keep jobs that never succeed for a person to inspect.
No Celery, RQ or Kafka. PostgreSQL is the only infrastructure.

The design is in `Job_Queue_Service_Design_v1.docx`. This README covers running,
testing and using the service. `LIMITATIONS.md` lists how it can still fail.

## Delivery guarantee

- **Acceptance.** After `201`, the job is committed and reaches `succeeded`, `dead` or `cancelled`.
- **Execution is at-least-once.** A handler can run more than once. A repeat happens after a
  lease expires, or after a retryable failure in which the partner may already have acted.
- **Submission is idempotent.** The same `Idempotency-Key` with the same request returns the
  original job (`200`). The same key with a different request returns `409`.

**Authors must:** send `job_id` as the partner idempotency key on every external call, make
database side effects idempotent, call `ctx.checkpoint()` before each external call, and raise
`PermanentError` or `RetryableError` correctly. Section 12.2 of the design has the full list.

## Run it locally (one command)

Requires Docker Desktop (or Docker Engine) with Compose v2.

```bash
scripts/local_start.sh            # start everything, create a local client key
scripts/local_start.sh --test     # also run the unit and integration tests
scripts/local_start.sh --smoke    # also submit a job and wait for it to succeed
scripts/local_stop.sh             # stop everything, keep the data
scripts/local_stop.sh --purge     # stop and delete the database, .env and .local/
```

`local_start.sh` writes the admin key to `.env` and the client key to `.local/api_key`.
Both files are git-ignored. The API is at http://localhost:8000.

## Quick start

Requires Docker with Compose.

```bash
ADMIN_KEY=change-me docker compose up --build -d

# Create a client key for namespace "acme" (admin key required; shown once)
curl -s -X POST localhost:8000/admin/keys \
  -H "X-Admin-Key: change-me" -H "Content-Type: application/json" \
  -d '{"namespace": "acme"}'
# -> {"key_id": "...", "namespace": "acme", "api_key": "jqk_..."}

# Submit a job (Idempotency-Key is required)
curl -s -X POST localhost:8000/jobs \
  -H "X-API-Key: jqk_..." -H "Idempotency-Key: welcome-42" \
  -H "Content-Type: application/json" \
  -d '{"job_name": "send_email", "payload": {"to": "a@example.com", "template": "welcome"}}'

# Check status
curl -s localhost:8000/jobs/<id> -H "X-API-Key: jqk_..."

# Health at a glance (admin key sees system-wide figures)
curl -s localhost:8000/stats -H "X-Admin-Key: change-me"
```

Services: `db` (PostgreSQL 15), `migrate` (runs once), `api` (port 8000), `worker` (2 replicas),
`purge` (retention, hourly), `partner` (mock partner with a receipt ledger).

## Contract

| Method and path | Purpose |
|---|---|
| `POST /jobs` | Submit. `Idempotency-Key` header required. `201` new, `200` replay, `409` conflict, `422` invalid, `413` too large. |
| `GET /jobs/{id}` | Status, attempt count, result, last error. Only inside the caller's namespace. |
| `GET /stats` | Counts by status. Client key: its namespace. Admin key: plus live workers, expired leases, dead and completed in the last 5 minutes, oldest runnable age per priority. |

Operator endpoints: `POST /jobs/{id}/retry` (admin, needs `expected_version`),
`POST /jobs/{id}/cancel` (client or admin), `POST /admin/keys`, `POST /admin/keys/{id}/revoke`,
`GET /healthz`, `GET /readyz`. Errors use one envelope:
`{"error": {"code": "...", "message": "...", "retry_after_seconds": null}}`.

## Job types

| Name | Behaviour |
|---|---|
| `send_email` | Calls the partner with `job_id` as the idempotency key. Timeout 30 s, 5 attempts. |
| `resize_image` | Checkpointed stand-in for image work. Requires a positive integer `width`. 3 attempts. |
| `noop` | Does nothing. 3 attempts. |

Register a new job type in `src/jobqueue/handlers.py`. Nothing else changes.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | required | `postgresql+psycopg://...` |
| `ADMIN_KEY` | required for admin | Shared admin key (Secrets Manager in AWS). |
| `LEASE_SECONDS` | 30 | Lease length. |
| `HEARTBEAT_SECONDS` | 10 | Lease renewal interval. |
| `SHUTDOWN_GRACE_SECONDS` | 30 | Time a worker has to finish after SIGTERM before it releases its lease. |
| `WORKER_POLL_SECONDS` | 1.0 | Idle poll interval. |
| `PARTNER_URL` | `http://localhost:8001` | Partner base URL. |
| `ENABLE_TEST_HANDLERS` | unset | `1` adds the `crash_test` poison-pill handler. Tests only. |
| `RETENTION_DAYS` / `PURGE_INTERVAL_SECONDS` | 30 / 3600 | Retention job. |

## Running the tests

Integration and chaos tests need a PostgreSQL database. Create one, then:

```bash
pip install -e ".[dev]"
export DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/jobqueue_test

ruff check src tests && ruff format --check src tests
mypy
python scripts/check_no_suppressions.py
pytest tests/unit tests/integration -q          # guarantees checked against PostgreSQL
pytest tests/chaos/test_chaos.py -q             # kills workers with SIGKILL mid-job
SOAK_JOBS=3000 SOAK_CHAOS_SECONDS=600 pytest tests/chaos/test_soak.py -s   # long soak
```

What the tests cover:

| Guarantee or behaviour | Test |
|---|---|
| Concurrent identical submissions create one job | `test_repo.py::test_concurrent_identical_submissions_create_one_job` |
| Claims are exclusive under contention | `test_repo.py::test_claims_are_exclusive_under_contention` |
| A zombie worker cannot overwrite a newer attempt | `test_repo.py::test_zombie_completion_is_refused_after_reclaim` |
| A poison pill reaches `dead` | `test_repo.py::test_poison_pill_reaches_dead_without_a_failure_report` |
| Operator retry keeps attempts, refuses stale versions | `test_repo.py::test_permanent_failure_dead_then_operator_retry_extends_budget` |
| Cancellation of queued and running jobs | `test_repo.py::test_cancel_*` |
| Shutdown releases the lease | `test_worker.py::test_shutdown_releases_the_lease` |
| A worker that lost its lease writes nothing | `test_worker.py::test_a_worker_that_lost_its_lease_does_not_write` |
| Namespaces are isolated | `test_repo.py::test_namespaces_are_isolated`, `test_api.py` |
| Retention deletes only old succeeded and cancelled jobs | `test_repo.py::test_purge_removes_old_terminal_jobs_only` |
| No loss and no unexplained duplicates under random kills | `tests/chaos/test_chaos.py` |

The chaos test checks everything against the partner's own receipt ledger, not against the
workers' view of events.

## Project layout

```
src/jobqueue/
  api.py          HTTP endpoints and error envelope
  repo.py         every SQL statement that changes job state (fenced, leased, idempotent)
  worker.py       claim loop, heartbeat thread, outcomes, shutdown
  handlers.py     job registry and built-in job types
  partner.py      mock partner with receipt ledger and failure injection
  stats.py        health and counts (cached 5 s)
  auth.py         client keys (SHA-256 digests only)
  backoff.py      retry delay (full jitter, cap, Retry-After)
  fingerprint.py  request fingerprint for idempotency
  purge.py        retention job
migrations/       Alembic schema (0001 is the whole initial schema)
tests/            unit, integration, chaos and soak
scripts/          suppression check
```

## Versions

Developed and tested locally on Python 3.12 and PostgreSQL 16. The brief and the CI workflow
target Python 3.11 and PostgreSQL 15. The SQL uses nothing newer than PostgreSQL 15, but the
CI run is the authority for those versions.
