# Deploy the job queue to AWS

Terraform creates the infrastructure. Ansible builds the image, runs the database
migration, starts the services, and runs a smoke test that proves the system works end to end.
Both are one command each, and every step prints what it did.

## What gets created

```
Internet
   │
   ▼
Application Load Balancer (public subnets, 2 AZs)
   │  :80 (or :443 with a certificate)
   ▼
API tasks (ECS Fargate, private subnets)  ──►  Worker tasks (ECS Fargate, 2+)
   │                                              │
   │         ┌──────────────────────────┐         │ calls partner.jobqueue.internal:8001
   └────────►│ PostgreSQL 15 (RDS)      │◄────────┘
             │ Multi-AZ, encrypted      │
             └──────────────────────────┘
Partner task (ECS Fargate) ◄── workers (service discovery)
Secrets Manager: database URL and admin key. ECR: container image. CloudWatch: logs and alarms.
```

Nothing except the load balancer has a public address. The database accepts connections
only from the application tasks.

## Cost and safety, read first

- Some parts of this stack bill by the hour while they run: the NAT gateway, the database
  (Multi-AZ doubles it), the load balancer, and the Fargate tasks. Check current AWS pricing.
  **Run `deploy/scripts/destroy.sh` when you finish.**
- These are demo defaults: HTTP instead of HTTPS, a public load balancer, no final database
  snapshot, and no deletion protection. The variables that change this are in
  `terraform/variables.tf`, and the production values are explained there.
- Terraform state contains the database password and the admin key. Keep the state bucket private.

## Prerequisites

| Tool | Version | Check |
|---|---|---|
| Terraform | 1.6 or newer | `terraform version` |
| AWS CLI | v2 | `aws --version` |
| Session Manager plugin | latest (needed for the partner check) | `session-manager-plugin` |
| Ansible | ansible-core 2.15 or newer | `ansible --version` |
| Docker | running | `docker info` |
| Python | 3.11 or newer (for Ansible) | `python3 --version` |
| Python `docker` package | latest | `python3 -c "import docker"` (install: `python3 -m pip install docker`) |

AWS credentials that can create VPC, ECS, RDS, ECR, IAM roles, Secrets Manager, ALB and
CloudWatch resources. For a demo account, an administrator user is simplest.

```bash
aws configure            # or: export AWS_PROFILE=yourprofile
aws sts get-caller-identity
pip install ansible-core
```

## Arch Linux

```bash
sudo pacman -S --needed terraform docker docker-buildx docker-compose
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"     # then log out and back in

# In the project virtual environment (Arch blocks system-wide pip installs):
python3 -m pip install ansible-core docker
```

`aws-cli-v2` comes from the AUR (for example with yay: `yay -S aws-cli-v2`).

## Free plan accounts

Some AWS accounts are on the free plan, which limits what you can create. The demo defaults fit it: one NAT gateway, Multi-AZ off, one day of backups. The NAT gateway and the load balancer are not covered by the free plan, so check the Billing page. If a deploy fails part-way, the resources that were created keep running and billing until you run `./destroy.sh` or deploy again to finish.

## Quick start

From the project root:

```bash
./deploy.sh         # first run creates the state storage, then deploys
./destroy.sh        # removes everything the deploy created (asks first)
```

The steps below do the same things by hand.

## Step 1: create the state bucket (once per account)

```bash
cd deploy/terraform/bootstrap
terraform init
terraform apply -var state_bucket=jobqueue-tfstate-<your-name>-2026
```

Bucket names are global, so use something unique. Note the bucket name.

## Step 2: configure the stack

```bash
cd deploy/terraform
cp backend.hcl.example backend.hcl            # set bucket = your bucket name
cp terraform.tfvars.example terraform.tfvars  # change region or other values if needed
```

## Step 3: deploy

```bash
cd deploy
./scripts/deploy.sh
```

This takes roughly 20 to 30 minutes the first time, mostly for the database and the NAT gateway.
The last lines show the API URL and where the admin key is stored.

## Step 4: check it works

These commands prove the system is running. Run them from `deploy/terraform`.

**1. The API answers.**
```bash
API=$(terraform output -raw api_url)
curl -s "$API/healthz"          # {"status":"ok"}
curl -s "$API/readyz"           # {"status":"ready"}   (checks the database)
```

**2. Read the admin key (it never appears in the output).**
```bash
SECRET_ARN=$(terraform output -raw admin_key_secret_arn)
ADMIN=$(aws secretsmanager get-secret-value --secret-id "$SECRET_ARN" \
  --query SecretString --output text)
```

**3. Create a client key and submit a job.**
```bash
KEY=$(curl -s -X POST "$API/admin/keys" -H "X-Admin-Key: $ADMIN" \
  -H "Content-Type: application/json" -d '{"namespace":"mentor-check"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["api_key"])')

curl -s -X POST "$API/jobs" -H "X-API-Key: $KEY" -H "Idempotency-Key: check-1" \
  -H "Content-Type: application/json" \
  -d '{"job_name":"send_email","payload":{"to":"mentor@example.com","template":"check"}}'
# Returns 201 with the job. Note the "id".

# Same key, same request: returns 200 with the same id (no duplicate job)
curl -s -X POST "$API/jobs" -H "X-API-Key: $KEY" -H "Idempotency-Key: check-1" \
  -H "Content-Type: application/json" \
  -d '{"job_name":"send_email","payload":{"to":"mentor@example.com","template":"check"}}'

curl -s "$API/jobs/<id>" -H "X-API-Key: $KEY"   # status becomes "succeeded"
```

**4. Operator health view.**
```bash
curl -s "$API/stats" -H "X-Admin-Key: $ADMIN"
# system.live_workers should be 2 or more
```

**5. The partner really received the call.** This asks the partner for its receipt ledger.
It needs the Session Manager plugin.
```bash
CLUSTER=$(terraform output -raw cluster_name)
PARTNER=$(terraform output -raw partner_service_name)
TASK=$(aws ecs list-tasks --cluster "$CLUSTER" --service-name "$PARTNER" \
  --query 'taskArns[0]' --output text)
aws ecs execute-command --cluster "$CLUSTER" --task "$TASK" --container partner --interactive \
  --command "python -c \"import urllib.request;print(urllib.request.urlopen('http://localhost:8001/receipts').read().decode())\""
# Look for an entry with "applied": true for the job id from step 3.
```

**6. Logs.** Open CloudWatch Logs, then the groups `/ecs/jobqueue-demo/worker` and
`/ecs/jobqueue-demo/api`. Workers log one JSON line per event:
`job_started`, `job_finished`, `job_retry_scheduled`, and `lease_lost` when a worker loses its lease.

**7. The release run itself.** The Ansible run already performed this check:
build, migration, services stable, and a smoke test that submits, replays, and waits for success.
Its output ends with the summary lines. To run only the smoke test again:
```bash
cd deploy
./scripts/deploy.sh --tags smoke
```

## Step 5: remove everything

```bash
cd deploy
./scripts/destroy.sh
```

Type the environment name when asked. The database and the logs are deleted, and so is
everything else the stack created. The state bucket from Step 1 is kept. Delete it by hand
if you no longer need it.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `AWS credentials do not work` | Run `aws configure` or set `AWS_PROFILE`. |
| `Create backend.hcl ...` | Copy the example and set the bucket name. |
| Database engine version rejected | The region may not offer `15` as a major version. Set `db_engine_version` to a full version such as `15.10` (list with `aws rds describe-db-engine-versions --engine postgres --query "DBEngineVersions[].EngineVersion"`). |
| `docker_image` unknown option | Run `ansible-doc community.docker.docker_image`, then fix the option name in `playbooks/deploy.yml`. |
| Migration exit code 1 | Open CloudWatch log group `/ecs/jobqueue-demo/migrate`. Usually the database is still starting: rerun `./scripts/deploy.sh --tags migrate,deploy`. |
| Services never become stable | The circuit breaker rolls back. Check the service events in the ECS console and the `api` or `worker` log group. |
| `/readyz` returns 503 | The API cannot reach the database. Check the secret value and the database security group. |
| Smoke job ends `dead` | Read `last_error` in the Ansible output. It usually means the partner is not reachable: check the partner service is running. |
| `FreeTierRestrictionError` | Your account is on the AWS free plan, which limits database backups and Multi-AZ. In `deploy/terraform/terraform.tfvars` set `db_multi_az = false` and `db_backup_retention_days = 1`, then run `./deploy.sh` again. Terraform continues from the resources already created. |
| `explicit deny in a service control policy` | Your AWS account belongs to an organization whose policy blocks this user for that service and region. Only the organization administrator can change it. Ask them which regions and services your user may use. Set `region` in `deploy/terraform/terraform.tfvars` to a region they allow, then run `./deploy.sh` again. If they allow nothing for this project, use an AWS account you administer. |
| Image architecture error (`exec format error`) | The image was built for the wrong CPU. The playbook builds `linux/amd64`, which is what Fargate uses here. |

## Limitations of this deployment

Also see `LIMITATIONS.md` in the project root for the service itself.

- The partner's receipt ledger is a SQLite file on the task's disk. It is lost when the task
  restarts. It is a test partner, not a real one.
- Workers scale on CPU. The design asks for scaling on queue depth; that needs a metric
  published from the database, which is not built yet.
- One NAT gateway by default, so one Availability Zone's outage cuts outbound access.
- HTTP by default. Add `certificate_arn` for HTTPS.
- The admin key is one shared secret.

## What was checked before this was handed over

The Terraform files parse as valid HCL (15 of 15). The Ansible playbook's YAML and the shell
scripts have valid syntax. The sandbox used to write these files had no AWS account, and it
could not download Terraform or the Ansible collections, so **nothing here has been applied
to AWS yet**. The first `deploy.sh` run is the real test. The troubleshooting table above lists
the most likely first-run problems.
