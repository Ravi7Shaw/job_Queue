# Limitations

How the service can still fail, and what to do about it. The design (section 23.2) has the
design-level list. This file adds what the implementation revealed.

## Delivery

1. **Repeated partner effects.** A job can run more than once (guarantee G-03). Two causes were
   observed in testing: a worker killed after its partner call, and a partner call that took
   effect but returned an error (for example a dropped response). In one chaos run without an
   idempotent partner, 24 extra effects occurred across 23 jobs. Each one followed a failed or
   abandoned attempt. Handlers must send `job_id` as the partner idempotency key (obligation O-01).
2. **Dead jobs can have partner effects.** A job can end `dead` after its partner call took effect
   (for example, the response was lost on every attempt). The job status says nothing about partner
   state. In the 800-job soak run without an idempotent partner, 2 jobs ended dead. The invariant
   checks did not inspect their partner receipts, so the effect count for those two is unknown.
3. **Zombie partner calls.** A worker that loses its lease can still have sent its partner call,
   and fencing cannot undo it. Fencing protects database state only.
4. **Cancellation is advisory.** A running job is cancelled at its next heartbeat or checkpoint,
   at most about 10 seconds later with default settings. A partner call already made stands.
5. **Blocking handlers.** A handler that blocks without calling `checkpoint()` is stopped only by
   the hard timeout, which exits the whole worker process. Other jobs in that process are not
   affected, because each process runs one job.

## Timing

6. **Lease detection is delayed.** A crashed worker is reclaimed about 30 seconds after its last
   renewal, plus the polling interval. Shorter leases recover faster but risk more false
   reclaims under load.
7. **Polling only.** Workers poll every `WORKER_POLL_SECONDS` (default 1 s) with jitter. There is
   no push notification, so queue latency is about one poll interval when workers are idle.
8. **Priority can starve.** Ordering is best-effort (C-06). Under sustained high-priority load,
   low-priority jobs can wait for a long time. Stats show the oldest runnable age per priority.
9. **Database clock dependency.** All lease expiry uses the database clock. A fault on the
   database clock would change when leases expire.

## Availability

10. **Failover window.** A database failover causes write errors for seconds to minutes.
   Submissions fail with `store_unavailable`, and the client retries with the same key. Committed
   data survives Multi-AZ failover, but this has not been tested on RDS.
11. **Single region.** There is no cross-region failover.
12. **Stats cache is per process.** `GET /stats` is cached for 5 seconds in each API process, so
    replicas can differ by up to 5 seconds.
13. **Revocation check on every request.** Each API request reads the key table, so a revoked key
    stops working at once. This adds one query per request.

## Security and operations

14. **Shared admin key.** Version 1 has one admin key. Operator actions cannot be traced to a
    person. Rotating the key means updating every operator and every service that holds it.
15. **Migrations use the application's database user in Compose.** The design calls for separate
    roles (section 16). The Compose stack does not provision them yet.
16. **Payloads are not encrypted at the application level.** They are encrypted at rest by RDS only.
17. **Personal data in payloads.** Payloads can contain personal data. They are not logged, but
    they are kept until the retention job deletes them, 30 days after the job finishes.
18. **Dead jobs are kept until deleted by hand.** They are never purged automatically. A growing
    dead set needs an operator process.
19. **No rate limiting.** Repeated bad credentials are not throttled.

## Retention and keys

20. **Idempotency keys expire with their job.** After the purge deletes a succeeded or cancelled
    job, its key can create a new job. Clients must not reuse keys older than the retention period.
21. **Purge is irreversible.** Deleted rows cannot be recovered from the service. Backups are the
    only route back.

## Testing gaps

22. **Performance targets are not measured.** The targets in design section 15 have not been
    verified.
23. **The partner is a mock.** The mock partner stores receipts in a SQLite file and has a single
    writer. It does not model real partner latency, rate limits or retry-after behaviour.
24. **Chaos kills are local.** The chaos test kills local processes with SIGKILL. It does not
    model machine loss, network partitions or a slow disk.
25. **Versions tested.** Local runs used Python 3.12 and PostgreSQL 16. CI targets Python 3.11
    and PostgreSQL 15. The Docker image was not built in the authoring environment.
26. **Migration downgrade is not tested.** Only forward migrations are exercised.

## Not built

27. **No metrics endpoint or tracing.** Operators use `/stats` and structured logs.
28. **No operator interface beyond HTTP.** There is no console or CLI.
29. **No per-entity ordering, cron schedules or priority aging** (out of scope; see design 5.2).
