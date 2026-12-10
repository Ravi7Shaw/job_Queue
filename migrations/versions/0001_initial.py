"""Initial schema: jobs, job_attempts, workers, api_keys.

Revision ID: 0001
Revises:
Create Date: 2026-12-08
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = [
    """
    CREATE TABLE api_keys (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      namespace text NOT NULL,
      key_digest bytea NOT NULL UNIQUE,
      label text,
      created_at timestamptz NOT NULL DEFAULT now(),
      revoked_at timestamptz
    )
    """,
    """
    CREATE TABLE jobs (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      namespace text NOT NULL,
      idempotency_key text NOT NULL,
      request_fingerprint bytea NOT NULL,
      job_name text NOT NULL,
      payload jsonb NOT NULL,
      priority integer NOT NULL DEFAULT 0 CHECK (priority BETWEEN -1000 AND 1000),
      run_at timestamptz NOT NULL,
      status text NOT NULL
        CHECK (status IN ('queued', 'running', 'succeeded', 'dead', 'cancelled')),
      attempt integer NOT NULL DEFAULT 0 CHECK (attempt >= 0),
      max_attempts integer NOT NULL CHECK (max_attempts >= 1),
      lease_token uuid,
      lease_expires_at timestamptz,
      worker_id uuid,
      cancel_requested boolean NOT NULL DEFAULT false,
      result jsonb,
      last_error text,
      version integer NOT NULL DEFAULT 0,
      created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      finished_at timestamptz,
      CONSTRAINT jobs_idempotency_unique UNIQUE (namespace, idempotency_key)
    )
    """,
    "CREATE INDEX jobs_claim_idx ON jobs (priority DESC, run_at, id) WHERE status = 'queued'",
    "CREATE INDEX jobs_lease_idx ON jobs (lease_expires_at) WHERE status = 'running'",
    "CREATE INDEX jobs_purge_idx ON jobs (finished_at) "
    "WHERE status IN ('succeeded', 'cancelled')",
    "CREATE INDEX jobs_status_idx ON jobs (status)",
    "CREATE INDEX jobs_namespace_status_idx ON jobs (namespace, status)",
    """
    CREATE TABLE job_attempts (
      id bigserial PRIMARY KEY,
      job_id uuid NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
      attempt integer NOT NULL,
      worker_id uuid,
      started_at timestamptz NOT NULL DEFAULT now(),
      ended_at timestamptz,
      outcome text CHECK (outcome IN (
        'succeeded', 'cancelled', 'retryable_error', 'permanent_error',
        'released', 'reclaimed', 'lease_lost')),
      error text,
      CONSTRAINT job_attempts_unique UNIQUE (job_id, attempt)
    )
    """,
    """
    CREATE TABLE workers (
      id uuid PRIMARY KEY,
      host text NOT NULL,
      version text NOT NULL,
      started_at timestamptz NOT NULL DEFAULT now(),
      last_seen_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX workers_seen_idx ON workers (last_seen_at)",
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS job_attempts")
    op.execute("DROP TABLE IF EXISTS workers")
    op.execute("DROP TABLE IF EXISTS jobs")
    op.execute("DROP TABLE IF EXISTS api_keys")
