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
  command -v "$tool" >/dev/null 2>&1 || fail "missing tool '$tool'. Install it (deploy/README.md, Prerequisites), then run again. Arch Linux: sudo pacman -S terraform docker docker-buildx"
done

python3 - <<'PY' || fail "Terraform 1.6 or newer is required."
import re, subprocess, sys
out = subprocess.run(["terraform", "version"], capture_output=True, text=True).stdout
match = re.search(r"v(\d+)\.(\d+)", out)
if not match or (int(match.group(1)), int(match.group(2))) < (1, 6):
    sys.exit(1)
print("   " + out.splitlines()[0])
PY

if ! docker info >/dev/null 2>&1; then
  fail "Docker is not running, or this user cannot reach it.
  Arch Linux: sudo systemctl enable --now docker
              sudo usermod -aG docker \$USER      (then log out and back in)"
fi

if ! docker buildx version >/dev/null 2>&1; then
  fail "docker buildx is missing (the image build needs it).
  Arch Linux: sudo pacman -S docker-buildx"
fi

if ! python3 -c "import docker, ansible" >/dev/null 2>&1; then
  fail "the Python packages 'docker' and 'ansible-core' must be installed in the Python that runs this script ($(command -v python3)).
  Run inside your virtual environment: python3 -m pip install docker ansible-core"
fi

aws sts get-caller-identity >/dev/null 2>&1 || fail "AWS credentials do not work. Run 'aws configure' (or set AWS_PROFILE), then run again."
echo "   Deploying as: $(aws sts get-caller-identity --query Arn --output text)"

cd "$DEPLOY/terraform"
if [ ! -f terraform.tfvars ]; then
  cp terraform.tfvars.example terraform.tfvars
  echo "Created terraform.tfvars from the example. Check the region in it before you continue."
fi
STACK_REGION="$(sed -n 's/^region[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' terraform.tfvars | head -n 1)"
echo "Stack region (terraform.tfvars): ${STACK_REGION:-unset}"

echo "== Terraform state storage (created once, then reused) =="
"$HERE/bootstrap.sh"

echo "== Terraform: create the infrastructure (services off) =="
terraform init -input=false -reconfigure -backend-config=backend.hcl
terraform apply -input=false -auto-approve -var deploy_services=false

echo "== Ansible: build the image, migrate, start the services, smoke-test =="
cd "$DEPLOY/ansible"
ansible-galaxy collection install -r requirements.yml
ansible-playbook playbooks/deploy.yml "$@"
