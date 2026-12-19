# StageGuard

StageGuard is a control plane for scheduling AWS dev and staging EC2 and RDS instances and estimating savings from sleep windows.

## Architecture

- `frontend/` provides a React and Vite dashboard for resources, schedules, savings, and audit events.
- `backend/` exposes the FastAPI API and stores inventory, schedules, overrides, and audit records in PostgreSQL through SQLAlchemy and Alembic.
- `engine/` discovers tagged resources, evaluates local-time windows, and reconciles live AWS state through boto3.
- `infra/iam-policy.json` defines the AWS permissions for the control plane.

The backend checks enabled saved schedules every 60 seconds and reconciles enrolled resources automatically. The most recently updated enabled schedule applies to all enrolled resources. A two-hour wake override takes precedence. Set `STAGEGUARD_SCHEDULER_ENABLED=false` to disable automatic reconciliation or adjust `STAGEGUARD_SCHEDULER_INTERVAL_SECONDS` (minimum 15). Run one scheduling backend process per database to avoid duplicate passes. Without a saved enabled schedule, the loop makes no AWS changes.

## Local demo

Install Docker with Compose, then run the following in PowerShell from the repository root.

```powershell
$env:STAGEGUARD_DEMO_MODE = 'true'
$env:STAGEGUARD_API_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose config --quiet
docker compose up --build
```

Open [the dashboard](http://localhost:5173) and enter the token from `$env:STAGEGUARD_API_TOKEN`. The simulator supplies tagged EC2 and RDS examples without AWS credentials. Try Wake (2h), edit the schedule, and run a dry reconcile to see planned actions in the audit feed. The simulator resets on backend restart, while PostgreSQL records persist. Use a fresh demo database when switching environments.

Stop the stack with `docker compose down`. To remove the local database and its history, use `docker compose down --volumes` only when that data is no longer needed. The Compose database password is for local development only.

For a hosted demo, set `STAGEGUARD_DEMO_MODE=true` and a strong `STAGEGUARD_API_TOKEN` on the backend, and use a dedicated database. Build the frontend with `VITE_STAGEGUARD_DEMO_MODE=true` and serve it behind an HTTPS reverse proxy that routes `/api` to the backend. Share the token through a secure channel. The Vite development server in Compose is intended for local use.

## Local live stack

With a restricted AWS profile signed in, run `./scripts/start-live.ps1 -Profile stageguard -Region ap-south-1` from the repository root. The script verifies an assumed role, migrates a separate SQLite database, and starts the API on port 8001 and dashboard on port 5174. It leaves the demo stack untouched. The dashboard token is in `.stageguard-run/live-token.txt`, which is ignored by Git.

The live inventory starts empty. Enroll an approved, tagged resource using the command in the Live deployment section below, with `DATABASE_URL` pointing to `backend/stageguard-live.db`. Use the same AWS profile and region as the running backend.

## Live deployment

Use a dedicated AWS role with the policy in `infra/iam-policy.json`, scoped to your account and regions. Supply credentials through the standard AWS credential chain and set `AWS_REGION`, `DATABASE_URL`, and a strong `STAGEGUARD_API_TOKEN`. Leave `STAGEGUARD_DEMO_MODE` unset or `false`. The Compose configuration does not pass AWS credentials into the backend by default. Configure the workload role in your deployment environment.

The live backend rejects AWS root identities. Use a restricted role or an IAM Identity Center profile. To enroll one approved resource locally, run the following from `backend/` in PowerShell after setting `DATABASE_URL` to a separate live database and `STAGEGUARD_DEMO_MODE=false`.

```powershell
$env:PYTHONPATH = (Resolve-Path ../engine).Path
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m app.enroll --profile stageguard-dev --region us-east-1 --type ec2 --resource-id i-REPLACE
```

The command reads AWS state and enrolls only the specified resource with the management tag. It does not start or stop instances. Use the same profile and region for the backend. The API uses the most recently updated enabled schedule for all enrolled resources. With no saved schedule it defaults to weekdays 09:00–19:00 in `Asia/Kolkata`. Test with `POST /api/reconcile?dry_run=true` before enabling a trusted timer. Use HTTPS, private networking, a managed database, and a secret manager in deployments. The API uses one shared bearer token and does not provide per-user authorization.

## IAM safety

Discovery and every reconciliation action require the exact live tag `stageguard:managed=true`. The engine rechecks AWS identity, tag, and state before calling start or stop. The IAM policy also conditions write permissions on that tag and explicitly denies changes when the tag is absent or different. This protects the interval between the tag check and the AWS action when the policy is attached to the acting role. Read-only describe and tag-list calls use `Resource: "*"`.

Restrict who can apply the management tag and scope the policy ARNs before deployment. A production resource carrying that tag is eligible for management. IAM condition key names are case-insensitive, so prevent conflicting tag keys that differ only by case. Verify effective permissions in your AWS account before enabling live reconciliation. RDS instances with replicas or in protected transitional states are skipped.

## Development checks

Install each Python module's requirements in a virtual environment, then run from the repository root.

```sh
ruff check backend/
ruff check engine/
pytest backend/tests/ -v
pytest engine/tests/ -v
python -m json.tool infra/iam-policy.json
```

Engine tests use moto and do not need AWS credentials. For the frontend, run `npm ci`, `npm run lint`, and `npm run build` inside `frontend/`. Run `npm run dev` there for the Vite development server with the API proxy configured through `API_PROXY_TARGET`.

See [the security review](SECURITY_REVIEW.md) for findings, verification, and remaining deployment considerations.
