#!/usr/bin/env bash
# Stop everything that scripts/local_start.sh started.
#
#   scripts/local_stop.sh            stop the containers, keep the data
#   scripts/local_stop.sh --purge    also delete the database, .env, .local/ and the test database
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PURGE=0
for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ "$PURGE" -eq 1 ]; then
  echo "--purge deletes the database volume, the test database container (jq-pg),"
  echo ".env (admin key) and .local/ (client key). Run scripts/local_start.sh --test to recreate the test database."
  read -r -p "Type 'purge' to continue: " answer
  [ "$answer" = "purge" ] || { echo "Cancelled. Nothing was deleted."; exit 1; }
fi

# Compose parses docker-compose.yml before it stops anything, and that needs ADMIN_KEY.
# Stopping does not use the key, so a placeholder is enough. This also lets --purge run after .env is gone.
export ADMIN_KEY="${ADMIN_KEY:-not-needed-to-stop}"

if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  echo "Docker is not running, so there are no containers to stop."
else
  echo "== Stopping the job queue containers =="
  if [ "$PURGE" -eq 1 ]; then
    docker compose down --volumes --remove-orphans
  else
    docker compose down --remove-orphans
  fi

  if docker ps -a --format '{{.Names}}' | grep -qx jq-pg; then
    echo "== Stopping the test database (jq-pg) =="
    if [ "$PURGE" -eq 1 ]; then
      docker rm -f jq-pg >/dev/null
    else
      docker stop jq-pg >/dev/null
    fi
  fi
fi

if [ "$PURGE" -eq 1 ]; then
  # Older versions of the compose file created this volume. Remove it if it is still there.
  docker volume rm jobqueue_partner-data >/dev/null 2>&1 || true
  rm -rf .local .env
  echo "Deleted .local/ and .env."
fi

echo
echo "Everything started by scripts/local_start.sh is stopped."
[ "$PURGE" -eq 1 ] || echo "Data was kept. Run scripts/local_stop.sh --purge to delete it too."
