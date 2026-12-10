#!/usr/bin/env bash
# Start the whole job queue on this machine with Docker: database, migration,
# API, two workers, the mock partner and the retention job. Then create a local
# client key and save it to .local/api_key.
#
#   scripts/local_start.sh            start (or repair) the stack
#   scripts/local_start.sh --test     also run the unit and integration tests
#   scripts/local_start.sh --smoke    also submit a job and wait until it succeeds
#
# Stop everything with scripts/local_stop.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

API="http://localhost:8000"
STATE_DIR="$ROOT/.local"
TEST_DB_URL="postgresql+psycopg://postgres:postgres@localhost:5432/jobqueue_test"
RUN_TESTS=0
RUN_SMOKE=0

for arg in "$@"; do
  case "$arg" in
    --test) RUN_TESTS=1 ;;
    --smoke) RUN_SMOKE=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

step() {
  echo
  echo "== $* =="
}

step "Prerequisites"
command -v docker >/dev/null 2>&1 || fail "Docker is not installed."
docker info >/dev/null 2>&1 || fail "Docker is not running. Start Docker Desktop, then run this again."
docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 is required (try: docker compose version)."
command -v curl >/dev/null 2>&1 || fail "curl is required."
command -v python3 >/dev/null 2>&1 || fail "python3 is required."
echo "Docker and Compose are ready."

step "Admin key (.env, git-ignored)"
if [ ! -f .env ]; then
  umask 077
  printf 'ADMIN_KEY=local-%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')" > .env
  echo "Created .env with a new admin key."
fi
ADMIN_KEY="$(sed -n 's/^ADMIN_KEY=//p' .env | head -n 1)"
[ -n "$ADMIN_KEY" ] || fail ".env has no ADMIN_KEY line. Add ADMIN_KEY=<any secret> to .env."
echo "Using the admin key from .env."

step "Starting the containers (the first run builds the images and takes a few minutes)"
docker compose up --build -d

step "Waiting for the API"
ready=0
for _ in $(seq 1 60); do
  if curl -fsS "$API/readyz" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then
  docker compose logs --tail 40 api || true
  fail "The API did not become ready. The logs are above."
fi
echo "API is ready at $API"

running_services="$(docker compose ps --services --status running)"
for service in partner worker; do
  if ! printf '%s\n' "$running_services" | grep -qx "$service"; then
    docker compose logs --tail 40 "$service" || true
    fail "The $service container is not running. Its logs are above."
  fi
done
echo "Partner and workers are running."

step "Local client key (namespace: local), saved to .local/api_key"
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"
KEY_FILE="$STATE_DIR/api_key"
if [ -s "$KEY_FILE" ] && curl -fsS "$API/stats" -H "X-API-Key: $(cat "$KEY_FILE")" >/dev/null 2>&1; then
  echo "The key in .local/api_key still works. Keeping it."
else
  umask 077
  RESPONSE="$(curl -fsS -X POST "$API/admin/keys" \
    -H "X-Admin-Key: $ADMIN_KEY" -H "Content-Type: application/json" \
    -d '{"namespace":"local"}')" || fail "Could not create a key. Check ADMIN_KEY in .env."
  printf '%s' "$RESPONSE" | python3 -c 'import json,sys; print(json.load(sys.stdin)["api_key"])' > "$KEY_FILE"
  echo "Created a new key and saved it to .local/api_key."
fi

if [ "$RUN_TESTS" -eq 1 ]; then
  step "Tests (unit and integration, against a local PostgreSQL 15 on port 5432)"
  if ! docker ps --format '{{.Names}}' | grep -qx jq-pg; then
    if docker ps -a --format '{{.Names}}' | grep -qx jq-pg; then
      docker start jq-pg >/dev/null
    else
      docker run -d --name jq-pg -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=jobqueue_test \
        -p 5432:5432 postgres:15 >/dev/null
    fi
  fi
  for _ in $(seq 1 30); do
    docker exec jq-pg pg_isready -U postgres >/dev/null 2>&1 && break
    sleep 1
  done
  python3 -m pytest --version >/dev/null 2>&1 || fail "pytest is not installed. Run: pip install -e \".[dev]\""
  DATABASE_URL="$TEST_DB_URL" python3 -m pytest tests/unit tests/integration -q
fi

if [ "$RUN_SMOKE" -eq 1 ]; then
  step "Smoke test: submit a job, replay it, wait for success"
  KEY="$(cat "$KEY_FILE")"
  IDEM="smoke-$(date -u +%Y%m%d%H%M%S)-$RANDOM"
  BODY='{"job_name":"send_email","payload":{"to":"local@example.com","template":"smoke"}}'
  JOB_ID="$(curl -fsS -X POST "$API/jobs" -H "X-API-Key: $KEY" \
    -H "Idempotency-Key: $IDEM" -H "Content-Type: application/json" -d "$BODY" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
  REPLAY_ID="$(curl -fsS -X POST "$API/jobs" -H "X-API-Key: $KEY" \
    -H "Idempotency-Key: $IDEM" -H "Content-Type: application/json" -d "$BODY" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
  [ "$JOB_ID" = "$REPLAY_ID" ] || fail "The replay created a different job."
  echo "Job $JOB_ID submitted; the replay returned the same job."
  STATUS="queued"
  for _ in $(seq 1 60); do
    STATUS="$(curl -fsS "$API/jobs/$JOB_ID" -H "X-API-Key: $KEY" \
      | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')"
    if [ "$STATUS" = "succeeded" ] || [ "$STATUS" = "dead" ]; then break; fi
    sleep 2
  done
  if [ "$STATUS" != "succeeded" ]; then
    LAST_ERROR="$(curl -fsS "$API/jobs/$JOB_ID" -H "X-API-Key: $KEY" \
      | python3 -c 'import json,sys; print(json.load(sys.stdin)["last_error"])')"
    echo "The job ended as '$STATUS'. Last error: $LAST_ERROR" >&2
    echo "--- partner logs ---" >&2
    docker compose logs --tail 20 partner >&2 || true
    echo "--- worker logs ---" >&2
    docker compose logs --tail 20 worker >&2 || true
    fail "The smoke test failed. The logs are above."
  fi
  echo "The job succeeded through the partner."
fi

step "Ready"
echo "API:          $API"
echo "Your key:     $(cat "$KEY_FILE")"
echo "Health:       curl -s $API/readyz"
echo "Your stats:   curl -s $API/stats -H \"X-API-Key: \$(cat .local/api_key)\""
echo "Submit a job: cd mentor && JQ_URL=$API JQ_KEY=\"\$(cat ../.local/api_key)\" ./post_job.sh"
echo "Stop:         scripts/local_stop.sh"
