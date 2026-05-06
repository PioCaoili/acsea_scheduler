# Academic Scheduling System

Deployment-ready academic scheduling system with a FastAPI backend, React frontend, MySQL database, and ASP/LP solver support.

This README is the primary handover guide for running and maintaining the software in a new repository. The handover repo should contain only runtime code, deployment configuration, database schema/migrations, and the canonical seed snapshot.

## Services

- Frontend: React + Vite, served by Nginx in Docker
- Backend: FastAPI + SQLAlchemy
- Database: MySQL
- Solvers: ASP through Clingo and LP through PuLP/HiGHS

## Repository Layout

```text
backend/                 FastAPI application, solver code, seed snapshot tooling
backend/app/             Backend runtime package
backend/seed_data/       Canonical seed snapshot
database/                MySQL schema and migrations
frontend/                React frontend and Nginx runtime config
scripts/                 Supported operational helper scripts
docker-compose.yml       Full-stack Docker Compose deployment
.env.example             Local Docker environment template
.env.vm.example          VM deployment environment template
```

## Prerequisites

Recommended handover path:

- Docker Desktop or Docker Engine with Docker Compose
- Git

Local development without Docker additionally requires:

- Python 3.11
- Node.js 20+
- MySQL 8+

## Quick Start With Docker

From the repository root:

```bash
docker compose up -d --build
```

Open:

- Frontend: `http://localhost:8080`
- Backend API docs: `http://localhost:8000/docs` when `API_DOCS_ENABLED=1`

Check service status:

```bash
docker compose ps
```

View backend logs:

```bash
docker compose logs -f backend
```

Stop the stack:

```bash
docker compose down
```

## Environment Setup

For local Docker runs:

```bash
cp .env.example .env
```

For a VM deployment:

```bash
cp .env.vm.example .env
```

Before deployment, change at least:

- `MYSQL_ROOT_PASSWORD`
- `CORS_ORIGINS`
- `BASIC_AUTH_ENABLED`
- `BASIC_AUTH_USERNAME`
- `BASIC_AUTH_PASSWORD`
- `FRONTEND_PORT`

The frontend should normally use `VITE_API_BASE_URL=/api` so browser traffic goes through the frontend Nginx reverse proxy.

## Seeding

The handover repo uses one canonical seed file:

```text
backend/seed_data/final_seed_snapshot.json
```

On first Docker startup, the backend applies this snapshot when the database is empty and `AUTO_SEED_ON_STARTUP=1`.

To apply the snapshot manually and wipe existing table data:

```bash
docker compose exec backend python seed_snapshot.py apply --in seed_data/final_seed_snapshot.json --purge
```

To capture the current database as the new canonical seed:

```bash
docker compose exec -T backend python seed_snapshot.py export --out seed_data/final_seed_snapshot.json
```

On Windows, the helper script can run the same workflow:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\seed_snapshot.ps1 -Action apply -Purge
powershell -ExecutionPolicy Bypass -File .\scripts\seed_snapshot.ps1 -Action capture
```

Commit `backend/seed_data/final_seed_snapshot.json` after capturing an approved seed state.

## Reset Database

To wipe the Docker MySQL volume and rebuild from the canonical snapshot:

```bash
docker compose down -v
docker compose up -d --build
```

The backend will seed automatically if `AUTO_SEED_ON_STARTUP=1`.

## Local Backend Development

From the repository root:

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Set database connection values in `backend/.env` before starting locally.

## Local Frontend Development

```bash
cd frontend
npm install
npm run dev
```

The development frontend defaults to Vite. Set `VITE_API_BASE_URL` when the backend is not reachable through the same origin.

## Production Notes

- Keep MySQL private to the Docker network or host.
- Do not expose the backend directly unless there is a specific operational reason.
- Put users behind the frontend Nginx service and route API traffic through `/api`.
- Enable basic auth for short internal deployments if full backend authentication is not being used.
- Use a strong database password and keep `.env` out of Git.
- Rebuild containers after source changes because the Compose setup copies code into images.

Rebuild after pulling code changes:

```bash
docker compose up -d --build backend frontend
```

## Validation Checklist

Before turning over or deploying a new clone:

1. `docker compose up -d --build` completes successfully.
2. `docker compose ps` shows the database, backend, and frontend running.
3. The frontend loads through `FRONTEND_PORT`.
4. `GET /health` responds from the backend.
5. The database contains master data from `final_seed_snapshot.json`.
6. A scheduler run can be started and inspected.
7. Manual upload validation works with an approved sample file.
8. No local `.env`, database, debug, backup, test, or research archive files are committed.

## Handover Scope

Keep in the deployment repo:

- `backend/app/`
- `backend/Dockerfile`
- `backend/docker-entrypoint.sh`
- `backend/requirements.txt`
- `backend/seed_snapshot.py`
- `backend/seed_data/final_seed_snapshot.json`
- `database/`
- `frontend/` runtime source and config
- `docker-compose.yml`
- `.env.example`
- `.env.vm.example`
- `.gitignore`
- `README.md`
- supported operational scripts in `scripts/`

Exclude from the deployment repo:

- raw department CSV folders
- manual checker run data
- thesis or paper artifacts
- temporary debug output
- local database files
- generated frontend build output
- backup seed snapshots
- test suites and repair scripts unless a separate maintainer repo is desired

## Support Commands

```bash
docker compose ps
docker compose logs -f backend
docker compose logs -f frontend
docker compose up -d --build
docker compose down
docker compose down -v
```

Use `docker compose down -v` only when you intentionally want to delete the database volume.
