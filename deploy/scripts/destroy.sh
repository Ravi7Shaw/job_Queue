#!/usr/bin/env bash
# Delete everything this stack created. Costs stop when this finishes.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE/../terraform"

echo "This deletes the database, the load balancer, the registry and the services."
read -r -p "Type the environment name to confirm (for example: demo): " confirm
ENV=$(grep -E '^environment' terraform.tfvars | cut -d'"' -f2 || true)
if [ "$confirm" != "$ENV" ]; then
  echo "Confirmation did not match. Nothing was deleted." >&2
  exit 1
fi
terraform destroy -input=false -auto-approve
