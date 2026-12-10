#!/usr/bin/env bash
# Deploy the job queue to AWS. Run from the project root: ./deploy.sh
#   ./deploy.sh                 full deploy (creates the state storage on the first run)
#   ./deploy.sh --tags smoke    only the smoke test
# The details are in deploy/README.md.
set -euo pipefail
cd "$(dirname "$0")"
exec deploy/scripts/deploy.sh "$@"
