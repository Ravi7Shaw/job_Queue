#!/usr/bin/env bash
# Run the database migration as a one-off Fargate task and fail unless it exits 0.
# Usage: run_migration.sh REGION CLUSTER TASK_FAMILY SUBNET_IDS SECURITY_GROUP_ID
set -euo pipefail

REGION="$1"
CLUSTER="$2"
FAMILY="$3"
SUBNETS="$4"
SG="$5"

TASK_ARN=$(aws ecs run-task \
  --region "$REGION" \
  --cluster "$CLUSTER" \
  --task-definition "$FAMILY" \
  --launch-type FARGATE \
  --count 1 \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SG],assignPublicIp=DISABLED}" \
  --query 'tasks[0].taskArn' --output text)

if [ -z "$TASK_ARN" ] || [ "$TASK_ARN" = "None" ]; then
  echo "run-task started no task. Check the 'failures' field: aws ecs run-task --help" >&2
  exit 1
fi
echo "migration task: $TASK_ARN"

aws ecs wait tasks-stopped --region "$REGION" --cluster "$CLUSTER" --tasks "$TASK_ARN"

EXIT_CODE=$(aws ecs describe-tasks --region "$REGION" --cluster "$CLUSTER" \
  --tasks "$TASK_ARN" --query 'tasks[0].containers[0].exitCode' --output text)
echo "migration exit code: $EXIT_CODE"

if [ "$EXIT_CODE" != "0" ]; then
  echo "Migration failed. Read the log group /ecs/<env>/migrate in CloudWatch." >&2
  exit 1
fi
