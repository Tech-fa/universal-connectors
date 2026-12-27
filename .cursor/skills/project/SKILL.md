---
name: project
description: Universal Connectors repo layout and commands. Use when working in this repository, starting the app, building the Vue frontend, running tests, or changing backend/frontend structure.
---

# Universal Connectors

Self-hosted FastAPI + Vue app served as one process.

## Layout

- `backend/` — Python 3.12+, FastAPI, Pydantic v2. Package `app`. Console script `connectors`.
- `backend/app/main.py` — FastAPI app. Management API under `/api`. Docs at `/docs`, `/redoc`, `/openapi.json`. Connector paths match `/{slug}-integration/`.
- `backend/app/static/` — production Vue build output. `npm run build` writes here.
- `backend/app/cli.py` — `connectors serve` (default port 8000) and `connectors migrate`.
- `backend/app/db.py` — SQLAlchemy 2 engine and session bound to `DATABASE_URL`.
- `backend/app/jobs/` — `jobs` table, `enqueue`/`schedule` helpers, handler registry, and the worker thread started by `connectors serve`.
- `backend/app/connectors/` — `base.py` has the declaration types and the form schema export; `registry.py` loads connectors and disables broken ones. To add a connector, add its package `connectors/<slug>/` and one line in `CONNECTORS`. Test fakes are in `backend/tests/fakes/connectors/`.
- `backend/app/kit/` — the only core module a connector may import, besides its own package: `store`, `vault`, `jobs`, `http` (retries 429 and 5xx), `errors`, `oauth`, and the declaration helpers. `backend/tests/test_connector_isolation.py` fails on any other `app` import or on importing another connector.
- `backend/app/integrations/` — `integrations` table and `save_integration`, which runs the connector's connection test after every save. `connectors/connection.py` has the test runner and result shape. `POST /api/integrations/{id}/test` runs it on demand.
- `backend/app/auth/` — `middleware.py` authenticates every `/api` and `/{slug}-integration` request by API key (`api_keys.py`) or, for `/api` only, by web session. Every new route must also declare its scope with a dependency from `scopes.py`: `require_permission`, `require_integration` or `require_connector`.
- `backend/alembic/` — Alembic environment and revisions. Applied on serve start.
- `backend/tests/` — routing, SPA fallback, Vite proxy, frontend build, Docker image, migrations, health, required stack. `conftest.py` blocks connections to outside hosts, so mock them.
- `frontend/` — Vue 3, TypeScript, Vite, Vue Router history mode.
- `Dockerfile` — builds the Vue app, installs the backend, runs `connectors serve`.
- `.github/workflows/ci.yml` — runs `scripts/ci.sh backend` and `scripts/ci.sh frontend` as two parallel jobs on every pull request, with a Postgres 16 service.
- `tests/` — repo-level pytest suite. CI runs this, then `scripts/test.sh`.
- `frontend/tests/` — Vitest tests.

Reserved prefixes that must not fall through to `index.html`: `/api`, `/docs`, `/redoc`, `/openapi.json`, and any path matching `/{slug}-integration/`. Any other path returns the Vue `index.html`.

## Commands

```bash
# Backend (from repo root, after pip install -e "./backend[dev]")
connectors serve
connectors serve --reload
connectors migrate

# Frontend development (proxies /api, /docs, /redoc, /openapi.json, and /{connector}-integration/ to FastAPI on port 8000)
cd frontend && npm install && npm run dev

# Production frontend build into backend/app/static/
cd frontend && npm run build

# Tests
bash scripts/ci.sh
bash scripts/test.sh            # ruff, mypy, pytest, eslint, vue-tsc, Vitest
bash scripts/test.sh backend    # or: frontend

# Image
docker build -t universal-connectors .
docker run --rm -p 8000:8000 --env-file .env universal-connectors
```

Development: start `connectors serve --reload` and `npm run dev`. Open the Vite origin. Production: `npm run build` then `connectors serve`, or run the Docker image. One process, one port.
