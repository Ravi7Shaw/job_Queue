#!/usr/bin/env bash
# One command to deploy the job queue to AWS. Run it from anywhere.
#
#   deploy/scripts/deploy.sh                 full deploy
#   deploy/scripts/deploy.sh --tags smoke    only the smoke test (after a deploy)
#
# Stops early, with a clear message, if a prerequisite or a config value is missing.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DEPLOY="$(cd "$HERE/.." && pwd)"

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

echo "== Checking prerequisites =="
for tool in terraform aws ansible-playbook ansible-galaxy docker python3; do
  command -v "$tool" >/dev/null 2>&1 || fail "missing tool '$tool'. Install it (deploy/README.md, Prerequisites), then run again."
done

python3 - <<'PY' || fail "Terraform 1.6 or newer is required."
import re, subprocess, sys
out = subprocess.run(["terraform", "version"], capture_output=True, text=True).stdout
match = re.search(r"v(\d+)\.(\d+)", out)
if not match or (int(match.group(1)), int(match.group(2))) < (1, 6):
    sys.exit(1)
print("   " + out.splitlines()[0])
PY

docker info >/dev/null 2>&1 || fail "Docker is not running. Start Docker Desktop (or the Docker service), then run again."

if ! python3 -c "import docker" >/dev/null 2>&1; then
  fail "the Python package 'docker' is missing (the Ansible build step needs it). Run: python3 -m pip install docker"
fi

aws sts get-caller-identity >/dev/null 2>&1 || fail "AWS credentials do not work. Run 'aws configure' (or set AWS_PROFILE), then run again."
echo "   Deploying as: $(aws sts get-caller-identity --query Arn --output text)"

if [ ! -f "$DEPLOY/terraform/backend.hcl" ] || grep -q "CHANGE-ME" "$DEPLOY/terraform/backend.hcl"; then
  echo "== Creating the Terraform state storage (first run only) =="
  "$HERE/bootstrap.sh"
fi

cd "$DEPLOY/terraform"
if [ ! -f terraform.tfvars ]; then
  cp terraform.tfvars.example terraform.tfvars
  echo "Created terraform.tfvars from the example. Review it before a production deploy."
fi

echo "== Terraform: create the infrastructure (services off) =="
terraform init -input=false -backend-config=backend.hcl
terraform apply -input=false -auto-approve -var deploy_services=false

echo "== Ansible: build the image, migrate, start the services, smoke-test =="
cd "$DEPLOY/ansible"
ansible-galaxy collection install -r requirements.yml
ansible-playbook playbooks/deploy.yml "$@"
