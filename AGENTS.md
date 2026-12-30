# Universal Connectors

Self-hosted FastAPI and Vue app served as one process on one port. The Vue app requires sign-in. The management API is under `/api`. API docs are at `/docs`, `/redoc`, and `/openapi.json`. Agent guides are at `/llms.txt` and `/docs/agents.md`. AI agents connect to `/mcp`. Connector paths match `/{slug}-integration/`.

How the product behaves is in [docs/knowledge/](docs/knowledge/README.md).

## Layout

- `backend/` — Python 3.12+, FastAPI, Pydantic v2. Package `app`. Console script `connectors`.
- `backend/app/main.py` — FastAPI app. Management API under `/api`. Docs at `/docs`, `/redoc`, `/openapi.json`. Agent guides at `/llms.txt` and `/docs/agents.md`. Connector paths match `/{slug}-integration/`.
- `backend/app/static/` — production Vue build output. `npm run build` writes here.
- `backend/app/cli.py` — `connectors serve` (default port 8000), `connectors migrate`, `connectors rotate-keys`, and `connectors reset-password`.
- `backend/app/vault.py` — envelope encryption for integration secrets, and `store_install_secret` for secrets of the whole install. The kit exposes it as `vault`.
- `backend/app/db.py` — SQLAlchemy 2 engine and session bound to `DATABASE_URL`.
- `backend/app/errors.py` — `ApiError`, the documented error-code list `ERROR_CODES`, and the handlers that give every error one JSON shape.
- `backend/app/openapi.py` — builds `/openapi.json` and serves `/docs` and `/redoc` with the files in `backend/app/api_docs/`. Access, idempotency and common error codes come from each route's dependencies.
- `backend/app/openapi_integration.py` — `/{slug}-integration/{id}/openapi.json` and `/docs` for one integration, cut out of the full document, with curl commands in `x-codeSamples`.
- `backend/app/agent_guide.py` — builds `/llms.txt` and `/docs/agents.md` from the OpenAPI document. A connector adds workflows as steps that name operation ids.
- `backend/app/mcp_server/` — the MCP endpoint `/mcp` for AI agents. `server.py` connects the `mcp` package to the app, `tools.py` has the read tools. They take an API key only and check scopes with the functions of `auth/scopes.py`.
- `backend/app/endpoint_docs.py` — `endpoint_docs(...)`, the rest of a route's documentation. The kit exposes it.
- `backend/app/first_run.py` — the first-run checklist: `GET /api/first-run`, `POST /api/first-run/dismiss`, and the one-row `first_run` table.
- `backend/app/alerts/` — tells an admin when an integration stops working: `incidents.py` follows status changes and delivers through the job queue, `messages.py` has the text, `routes.py` has `/api/alerts`.
- `backend/app/webhooks/` — tells another system when stored records change: `events.py` saves the events in the transaction of the record, `deliver.py` sends them through the job queue, `signing.py` signs them and has the text on how to verify, `routes.py` has `/api/integrations/{id}/webhooks`.
- `backend/app/outbound.py` — `check_url`, `post_json` and `post_bytes`, the only way to call an address that a person typed in. It refuses private networks.
- `backend/app/idempotency.py` — `Idempotency-Key` store, the `require_idempotency` dependency, and the daily clean-up of rows older than 24 hours. The kit exposes the dependency as `require_idempotency`.
- `backend/app/request_id.py` — the outermost middleware. It sets `request.state.request_id` and the `X-Request-Id` response header.
- `backend/app/logging.py` — JSON logs on stdout, request/integration/job ids, and the secret redaction filter.
- `backend/app/pagination.py` — `PageParams`, `paginate` (database query) and `paginate_items` (list in memory) for every list endpoint.
- `backend/app/settings.py` — settings from the process environment and `.env`. Process environment wins.
- `backend/app/auth/` — first-admin setup, sign-in, sessions, CSRF, sign-in rate limit, API key authentication (`api_keys.py`), and scopes (`scopes.py`). `middleware.py` authenticates every `/api`, `/{slug}-integration` and `/mcp` request by API key or, for `/api` only, by web session. Every new route must also declare its scope with a dependency from `scopes.py`: `require_permission`, `require_integration`, `require_all_integrations` or `require_connector`.
- `backend/app/people/` — invites, the list of people, and removing a person. Joining with an invite and changing a password are in `auth/routes.py`.
- `backend/app/api_keys/` — create, list, revoke, and rotate API keys.
- `backend/app/call_log/` — `api_call_log` table, the middleware that records each API call, the daily retention job, and `GET /api/call-log`.
- `backend/app/security_headers.py` — security headers, CORS, trusted proxies, and the OAuth-callback HTTPS check.
- `backend/app/jobs/` — `jobs` table, `enqueue`/`schedule` helpers, handler registry, the worker thread started by `connectors serve`, `retention.py` with the daily clean-up of finished runs and jobs, and `connector_jobs.py` which records each connector job run, retries failures, and keeps sync state.
- `backend/app/connectors/` — `base.py` has the declaration types and the form schema export; `registry.py` loads connectors and disables broken ones. To add a connector, add its package `connectors/<slug>/` and one line in `CONNECTORS`. Test fakes are in `backend/tests/fakes/connectors/`.
- `backend/app/kit/` — the only core module a connector may import, besides its own package: `store`, `vault`, `jobs` (enqueue, schedule, and sync progress), `http` (retries 429 and 5xx), `errors`, `oauth`, `require_idempotency`, `endpoint_docs`, and the declaration helpers. `backend/tests/test_connector_isolation.py` fails on any other `app` import or on importing another connector.
- `backend/app/integrations/` — `integrations` table, create/list/read/change routes under `/api/integrations`, draft saves, form validation, `set_status`, status history, pause and resume, and `save_integration`, which runs the connector's connection test after a submit. Secret fields are returned as `{set, last4}`. `connectors/connection.py` has the test runner and result shape. `POST /api/integrations/{id}/test` runs it on demand. `POST /api/integrations/{id}/sync` starts a sync now or a full resync. `DELETE /api/integrations/{id}` and `delete.py` stop the integration, call `on_delete`, revoke the OAuth token, and remove its records and credentials.
- `backend/alembic/` — Alembic environment and revisions. Applied on serve start.
- `backend/tests/` — routing, SPA fallback, Vite proxy, frontend build, Docker image, migrations, health, auth, API keys, API key auth, scopes, errors, pagination, API documentation, call log, connectors, required stack. `conftest.py` blocks connections to outside hosts, so mock them.
- `frontend/` — Vue 3, TypeScript, Vite, Vue Router history mode.
- `frontend/tests/` — Vitest tests.
- `Dockerfile` — Node builds the Vue app, a slim Python image runs it as a normal user.
- `docker-compose.yml` — starts the app and Postgres 16. Postgres is not published to the host.
- `.github/workflows/ci.yml` — runs `scripts/ci.sh backend` and `scripts/ci.sh frontend` as two parallel jobs on every pull request, with a Postgres 16 service.
- `tests/` — repo-level pytest suite. CI runs this, then `scripts/test.sh`.
- `docs/knowledge/` — current product behaviour, one page per subject.

Reserved prefixes that must not fall through to `index.html`: `/api`, `/docs`, `/redoc`, `/openapi.json`, `/llms.txt`, `/mcp`, `/.well-known`, and any path matching `/{slug}-integration/`. Any other path returns the Vue `index.html`.

## Commands

```bash
# Setup (from repo root)
python3.12 -m venv backend/.venv
backend/.venv/bin/pip install -e "./backend[dev]"
cd frontend && npm install && npm run build && cd ..
cp .env.example .env
# Set DATABASE_URL, MASTER_KEYS, and PUBLIC_URL in .env

# Backend (from repo root, after pip install -e "./backend[dev]")
connectors serve
connectors serve --reload
connectors migrate

# Frontend development (proxies /api, /docs, /redoc, /openapi.json, /llms.txt, /mcp, and /{connector}-integration/ to FastAPI on port 8000)
cd frontend && npm install && npm run dev

# Production frontend build into backend/app/static/
cd frontend && npm run build

# Tests
bash scripts/ci.sh
bash scripts/test.sh            # ruff, mypy, pytest, eslint, vue-tsc, Vitest
bash scripts/test.sh backend    # or: frontend

# Image
docker compose up --build
docker build -t universal-connectors .
docker run --rm -p 8000:8000 --env-file .env universal-connectors
```

Development: start `connectors serve --reload` and `npm run dev`. Open the Vite origin. Production: `npm run build` then `connectors serve`, or run the Docker image. One process, one port.

The project suite starts `postgres:16` with Docker. To run the database tests without Docker, set `TEST_POSTGRES_BIN` to the `bin` directory of a local Postgres 16 or later. The Docker image test still needs Docker.

## Rules

- Do not commit `.env` or secret values.
- Do not let reserved paths fall through to the Vue `index.html`.
- A connector may import only `app.kit` and its own package. It must not import other `app` modules or another connector.
- Add a connector by adding `backend/app/connectors/<slug>/` and one line in `CONNECTORS` in `backend/app/connectors/registry.py`. Core code stays unchanged.
- Cookie-authenticated writes to `/api` need the `X-CSRF-Token` header.
- API keys are sent as `Authorization: Bearer` or `X-API-Key`. Connector paths and `/mcp` accept a key only, not a web session. The exceptions are `GET /{slug}-integration/{id}/openapi.json` and `/docs`, which accept both.
- Every new `/api` or `/{slug}-integration` route must declare its scope with `require_permission`, `require_integration`, `require_all_integrations`, or `require_connector`.
- Every `/api` or `/{slug}-integration` route passes `endpoint_docs(...)` to its decorator, and every parameter, body field and response field has a `description` and `examples`. `backend/tests/test_openapi_quality.py` names what is missing.
- Raise `ApiError` with a code from `ERROR_CODES` for every refused call. A new code also needs a row in `docs/knowledge/api-responses.md`; a test compares the two.
- Every list endpoint takes `page: PageParams` and returns `paginate` or `paginate_items`: `{items, next_cursor}`.
- Public API routes: `GET /api/health`, `GET /api/auth/session`, `POST /api/auth/sign-in`, `POST /api/auth/setup`, `POST /api/auth/invite`, `POST /api/auth/accept-invite`, and `GET /api/oauth/callback`.

## Knowledge

- [docs/knowledge/README.md](docs/knowledge/README.md) — index of behaviour pages
