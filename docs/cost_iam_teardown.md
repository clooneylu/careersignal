# Automated refresh: architecture, IAM, cost, operations, teardown

## Architecture

```
EventBridge Scheduler ──(cron, UTC)──> ECS Fargate task (ARM64, 0.5 vCPU / 1 GB)
  daily   17 6 * * *  : refresh.py daily    (WARN layoffs, Indeed postings index)
  monthly 47 7 2 * *  : refresh.py monthly  (BLS JOLTS)
                                  │  image from ECR (careersignal-refresh:v1)
                                  ├─> RDS MySQL (security group allows 3306 only from the task's SG)
                                  ├─> S3 careersignal-lake-<account>  (bronze raw files + .meta.json, silver parquet)
                                  └─> CloudWatch Logs /ecs/careersignal-refresh (30-day retention)
Secrets (DB password, BLS key): SSM Parameter Store SecureString /careersignal/*
All resources are in one CloudFormation stack: infra/refresh-stack.yaml (stack name careersignal-refresh).
```

Every step is idempotent (upserts, or `INSERT IGNORE` against a NULL-safe `dedupe_key`), so a retry or a
double run does not duplicate rows. Each loader writes pass/reject counts to `etl_run_log` and `dq_reject`.
The wrapper (`scripts/refresh.py`) prints a source-freshness line and exits non-zero if any step fails.

## IAM (least privilege)

| Principal | Allowed | Why |
|---|---|---|
| DB user `etl_rw` | `SELECT, INSERT, UPDATE, DELETE` on `careersignal.*` only (no CREATE/DROP/ALTER; verified: CREATE is denied) | The job only loads data. Schema changes stay with the admin user. |
| Task execution role | AWS managed `AmazonECSTaskExecutionRolePolicy` + `ssm:GetParameters` on `/careersignal/*` + `kms:Decrypt` only via SSM | Pull image, write logs, inject the two secrets. |
| Task role (the job's own code) | `s3:PutObject` on the lake bucket only | Mirror raw/silver files. Cannot read other buckets or touch other services. |
| Scheduler role | `ecs:RunTask` on this task definition family, `iam:PassRole` on the two roles above | Start exactly this task. |
| Task security group | No inbound rules; RDS SG gets one inbound rule: 3306 from the task SG | Nothing can connect to the task; only the task can reach the DB by SG. |

Network (updated 2026-12-02): the RDS instance is `PubliclyAccessible=No`. Its security group accepts port 3306 only from the refresh task SG and the app SG; the laptop rule was removed. To work from a laptop again (Workbench, local scripts), temporarily set public access to Yes and add a /32 rule, then undo it.
Known gaps (honest list): The task runs in a
public subnet with a public IP so it can reach the data sources without a NAT gateway (a NAT would add about $32/month).
The admin DB password was rotated on 2026-12-02 (the new value is only in the local `.env`); the `etl_rw` and `app_ro` passwords are separate and unchanged.

## Cost (estimates from published rates, not from a bill: check the AWS Pricing Calculator)

| Item | Estimate |
|---|---|
| Fargate ARM64, 0.5 vCPU + 1 GB, about 1 minute per daily run | about $0.0003 per run, roughly $0.01 per month |
| ECR (160 MB image, keep last 5) | about $0.02 per month |
| S3 (about 24 MB per daily run of raw copies, about 0.7 GB per month) | about $0.02 per month, growing slowly |
| CloudWatch Logs (a few KB per run, 30-day retention) | under $0.01 per month |
| SSM Parameter Store (standard SecureString) | free |
| EventBridge Scheduler (about 31 invocations per month) | free tier |
| **Automation total** | **about $0.10 per month** |
| RDS `db.t4g.micro` + 20 GB (the dominant cost, from the earlier plan) | about $15 to $20 per month |

No AWS Budget alarm exists yet in this account. Create one (Billing, Budgets, monthly cost budget, $50, email alert).

## Operations

```bash
# run a job now (daily | monthly | warn | indeed | bls)
aws ecs run-task --region us-east-2 --cluster careersignal --task-definition careersignal-refresh \
  --launch-type FARGATE --overrides '{"containerOverrides":[{"name":"refresh","command":["daily"]}]}' \
  --network-configuration "awsvpcConfiguration={subnets=[subnet-0e5c5e3ead78bf7c0],securityGroups=[<TaskSecurityGroup output>],assignPublicIp=ENABLED}"

# read the latest logs
aws logs tail /ecs/careersignal-refresh --region us-east-2 --since 1d

# ship a new version of the code
docker build --platform linux/arm64 --provenance=false -t <RepositoryUri>:v2 . && docker push <RepositoryUri>:v2
aws cloudformation deploy ... --parameter-overrides ImageTag=v2 ...   # (same parameters as the first deploy)
```

Data freshness (fixed 2026-12-02): the WARN mirror on Hugging Face stopped updating on 2026-09-25, so the daily job also downloads NextChapter's live WARN file (CC BY 4.0, 48 states, notices from 2024-12) and loads only notices newer than the mirror's last update (no double counting). The log line `[freshness] WARN newest notice_date=... -> OK` now measures that live file; a stale warning fires after 7 days without a new notice. Layoffs counted from 2026-09-25 onward come from the live file, whose industry mapping is the same keyword guess. Indeed's
index is daily data but published weekly. BLS JOLTS is monthly.

## Teardown (after grading)

```bash
aws s3 rm s3://careersignal-lake-<ACCOUNT_ID> --recursive --region us-east-2        # bucket must be empty
aws cloudformation delete-stack --stack-name careersignal-refresh --region us-east-2 # ECR (emptied on delete), cluster, roles, schedules, log group, SG rule
aws ssm delete-parameters --names /careersignal/DB_PASSWORD /careersignal/BLS_API_KEY --region us-east-2
# then the database itself:
aws rds delete-db-instance --db-instance-identifier careersignal-db --skip-final-snapshot --delete-automated-backups --region us-east-2
```

## Streamlit app on ECS Fargate (stack `careersignal-app`, infra/app-stack.yaml)

```
Internet --HTTP:80--> ALB (SG: 80 from anywhere) --8501--> Fargate task (SG: 8501 only from the ALB SG)
                                                              ├─> RDS MySQL 3306 (RDS SG allows the app SG), user app_ro (SELECT only)
                                                              └─> Neo4j Aura (outbound TLS, neo4j+s)
Secrets /careersignal/APP_DB_PASSWORD and /careersignal/NEO4J_PASSWORD come from SSM SecureString.
```

| Principal | Allowed |
|---|---|
| App task role | Nothing (the app code calls no AWS APIs) |
| App execution role | Managed task-execution policy + `ssm:GetParameters` on the two app parameters only |
| DB user `app_ro` | `SELECT` on `careersignal.*` |

Cost estimate (published rates, not a bill): Fargate ARM64 0.5 vCPU + 1 GB running 24/7 about $14/month; ALB about $16/month plus small usage;
CloudWatch Logs and ECR under $1. **About $30/month while it runs.** To pause: `aws cloudformation deploy ... DesiredCount=0` (stops Fargate cost, the ALB still bills).
Known gaps: HTTP only (no domain, so no certificate); the task has a public IP (no NAT gateway, saves about $32/month) but its SG only accepts the ALB.

Ship a new version: build `--platform linux/arm64 --provenance=false`, push to the `careersignal-app` ECR repo with a new tag, redeploy with `ImageTag=<tag>`.
Teardown: `aws cloudformation delete-stack --stack-name careersignal-app --region us-east-2` (ECR is emptied on delete); then `aws ssm delete-parameters --names /careersignal/APP_DB_PASSWORD /careersignal/NEO4J_PASSWORD`.

## Observability (stack `careersignal-monitoring`, infra/monitoring-stack.yaml)

- **Logs:** `/ecs/careersignal-app` and `/ecs/careersignal-refresh` (30-day retention). The refresh job prints `[refresh] OK/FAIL`, `[freshness] ...` and a final `failed steps:` line.
- **Dashboard:** CloudWatch dashboard `careersignal` (requests and 5xx, healthy tasks, response time, app CPU/memory, database CPU/connections, refresh job counts, latest refresh log lines).
- **Alarms (email through SNS topic `careersignal-alerts`; the subscriber must click the confirmation link):**

| Alarm | Fires when |
|---|---|
| careersignal-app-no-healthy-task | no healthy app task for 3 minutes (site down) |
| careersignal-app-5xx | 5 or more server errors in 5 minutes |
| careersignal-app-high-cpu | app CPU above 85% for 15 minutes |
| careersignal-refresh-step-failed | any refresh step logs FAIL |
| careersignal-refresh-not-running | no refresh job succeeded in 26 hours (missing data counts as breaching) |
| careersignal-warn-source-stale | the WARN upstream mirror is more than 7 days old (now OK after the live top-up source was added) |
| careersignal-db-low-storage / high-cpu | under 2 GB free, or CPU above 80% for 15 minutes |

- Cost: alarms about $0.10 each beyond the 10 free; dashboard free for the first 3; metric filters and SNS email are negligible. Roughly $0.50 per month.
- Teardown: `aws cloudformation delete-stack --stack-name careersignal-monitoring --region us-east-2`.

## Data catalog

`data_catalog` (MySQL) lists 12 datasets with owner, source URL, license, refresh policy, last accessed, sensitivity, retention and PII handling.
Definitions are in `scripts/10_catalog.py`; it runs at the end of every daily and monthly refresh and is shown on the app's "Data and sources" tab.

## Team access (roles created 2026-12-02, `scripts/11_team_access.py`)

| Role / user | Privileges on `careersignal.*` | For |
|---|---|---|
| `team_dev` (role) | SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP | teammates who change data or tables |
| `team_read` (role) | SELECT | reviewers, graders |
| `etl_rw` (service) | SELECT, INSERT, UPDATE, DELETE | refresh job |
| `app_ro` (service) | SELECT | Streamlit app |
| `admin` | everything | owner only, never shared |

Per-person users are created with `python 11_team_access.py alice:team_dev bob:team_read` (generated passwords are printed once). Nobody gets `admin`.
Because the database is private, teammates cannot connect from a laptop. To grant access: temporarily set public access to Yes and add their IP /32 to the RDS security group, then undo it.
