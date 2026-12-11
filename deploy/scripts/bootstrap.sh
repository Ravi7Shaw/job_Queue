#!/usr/bin/env bash
# Create the S3 bucket that holds Terraform state, then write deploy/terraform/backend.hcl.
# Running it again reuses what exists. The region is the one in terraform.tfvars.
#
# The bucket name is jobqueue-tfstate-<your AWS account id> unless STATE_BUCKET is set.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DEPLOY="$(cd "$HERE/.." && pwd)"

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

command -v aws >/dev/null 2>&1 || fail "AWS CLI is not installed."
command -v terraform >/dev/null 2>&1 || fail "Terraform is not installed."

ACCOUNT="$(aws sts get-caller-identity --query Account --output text 2>/dev/null)" \
  || fail "AWS credentials do not work. Run 'aws configure' (or set AWS_PROFILE)."
# Use the same region as the stack (terraform.tfvars), so the state and the resources sit together.
REGION=""
if [ -f "$DEPLOY/terraform/terraform.tfvars" ]; then
  REGION="$(sed -n 's/^region[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$DEPLOY/terraform/terraform.tfvars" | head -n 1)"
fi
REGION="${REGION:-${AWS_REGION:-us-east-1}}"
BUCKET="${STATE_BUCKET:-jobqueue-tfstate-$ACCOUNT}"

echo "Account: $ACCOUNT"
echo "Region:  $REGION (from terraform.tfvars)"
echo "State bucket: $BUCKET"

cd "$DEPLOY/terraform/bootstrap"
terraform init -input=false >/dev/null

# Older versions of this kit created a DynamoDB lock table. Forget it in Terraform's records, so
# this run does not try to delete it (the same organization policy may block that). The table
# stays in AWS. It costs nothing while idle; delete it in the console if you want it gone.
if terraform state list 2>/dev/null | grep -qx 'aws_dynamodb_table.locks'; then
  terraform state rm aws_dynamodb_table.locks >/dev/null
  echo "Removed the old DynamoDB lock table from Terraform's records (the table itself is kept)."
fi

LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT
if ! terraform apply -input=false -auto-approve \
  -var "state_bucket=$BUCKET" -var "region=$REGION" >"$LOG" 2>&1; then
  cat "$LOG" >&2
  if grep -qiE "explicit deny|service control policy|AccessDenied|not authorized" "$LOG"; then
    fail "AWS refused to create the Terraform state storage. Your account has an organization
policy (a service control policy) that blocks S3 for this user. Only the
organization's administrator can change it. Ask them to allow s3:CreateBucket for this
user, or run the deploy with an AWS account you administer."
  fi
  fail "bootstrap failed. The output above shows why."
fi

cat > "$DEPLOY/terraform/backend.hcl" <<HCL
bucket       = "$BUCKET"
key          = "demo/terraform.tfstate"
region       = "$REGION"
use_lockfile = true
encrypt      = true
HCL

echo "Wrote deploy/terraform/backend.hcl. The state storage is ready."
