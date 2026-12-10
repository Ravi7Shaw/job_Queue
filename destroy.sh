#!/usr/bin/env bash
# Delete everything the deploy created in AWS. Run from the project root: ./destroy.sh
# The Terraform state bucket is kept on purpose, so a later ./deploy.sh can reuse it.
set -euo pipefail
cd "$(dirname "$0")"
exec deploy/scripts/destroy.sh "$@"
