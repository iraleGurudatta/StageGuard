# Repository Guidelines

StageGuard is an AWS development and staging auto-sleep and FinOps control plane. The repository currently contains scaffolding; keep changes focused and avoid adding product behavior without a defined feature request.

## Project Structure & Module Organization

- `backend/app/` contains the FastAPI application; `backend/migrations/` holds Alembic setup; `backend/tests/` contains API tests.
- `engine/stageguard_engine/` is the boto3 scheduling package; `engine/tests/` contains isolated AWS tests using moto.
- `frontend/src/` contains the React UI and styles. Vite, ESLint, Tailwind, and PostCSS configuration live in `frontend/`.
- `infra/` contains IAM policy JSON. `docker-compose.yml` defines PostgreSQL 16, backend, and frontend services.

## Build, Test, and Development Commands

- `docker compose config` validates the Compose file; `docker compose up --build` starts the local stack.
- `cd backend && pip install -r requirements.txt` installs API tools; run locally with `uvicorn app.main:app --reload`.
- `cd engine && pip install -r requirements.txt` installs the scheduler and test dependencies.
- `cd backend && ruff check . && pytest` lints and tests the API; use the same command from `engine/` for the AWS package.
- `cd frontend && npm install && npm run dev` starts Vite. `npm run lint` checks JavaScript; `npm run build` creates the production bundle.

## Coding Style & Naming Conventions

Use Python 3.11+ with Ruff's configured 100-character line length. Name Python modules and functions in `snake_case`, classes in `PascalCase`, and tests `test_*.py`. In the frontend, use two-space indentation, single-quoted JavaScript strings, `PascalCase` React components, and `camelCase` functions. Keep lint configuration and dependency declarations with their respective module.

## Testing Guidelines

Backend and engine use pytest; keep tests under each module's `tests/` directory. Use moto instead of live AWS accounts for engine tests. Frontend verification currently consists of ESLint and the Vite production build. No coverage threshold is configured; add focused tests for new behavior.

## Commits & Pull Requests

The Git history has no commits yet, so no repository-specific commit convention is established. Use short, imperative subjects such as `Add API health endpoint`. PRs should explain the change, note validation commands and results, link related issues when applicable, and include screenshots for visible UI changes.

## Security & Configuration

Never commit credentials or production secrets. The Compose database password is local-development-only. Keep AWS permissions limited to StageGuard-managed dev/staging resources and preserve the policy's resource-tag conditions.
