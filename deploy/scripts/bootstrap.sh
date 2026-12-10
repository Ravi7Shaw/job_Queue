#!/usr/bin/env bash
# Create, once, the S3 bucket and DynamoDB table that hold Terraform state, then write
# deploy/terraform/backend.hcl. Running it again reuses what exists.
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
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
if [ -z "$REGION" ]; then
  REGION="$(aws configure get region 2>/dev/null || true)"
fi
REGION="${REGION:-us-east-1}"
BUCKET="${STATE_BUCKET:-jobqueue-tfstate-$ACCOUNT}"

echo "Account: $ACCOUNT"
echo "Region:  $REGION"
echo "State bucket: $BUCKET"

cd "$DEPLOY/terraform/bootstrap"
terraform init -input=false >/dev/null

LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT
if ! terraform apply -input=false -auto-approve \
  -var "state_bucket=$BUCKET" -var "region=$REGION" >"$LOG" 2>&1; then
  cat "$LOG" >&2
  if grep -qiE "explicit deny|service control policy|AccessDenied|not authorized" "$LOG"; then
    fail "AWS refused to create the Terraform state storage. Your account has an organization
policy (a service control policy) that blocks S3 or DynamoDB for this user. Only the
organization's administrator can change it. Ask them to allow s3:CreateBucket and
dynamodb:CreateTable for this user, or run the deploy with an AWS account you administer."
  fi
  fail "bootstrap failed. The output above shows why."
fi

cat > "$DEPLOY/terraform/backend.hcl" <<HCL
bucket         = "$BUCKET"
key            = "demo/terraform.tfstate"
region         = "$REGION"
dynamodb_table = "jobqueue-tf-locks"
encrypt        = true
HCL

echo "Wrote deploy/terraform/backend.hcl. The state storage is ready."
