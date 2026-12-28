# Universal Connectors

Self-hosted universal connector. FastAPI and Vue run as one process on one port.

## Quick start

```bash
python3.12 -m venv backend/.venv
backend/.venv/bin/pip install -e "./backend[dev]"
cd frontend && npm install && npm run build && cd ..
cp .env.example .env
# Set DATABASE_URL, MASTER_KEYS, and PUBLIC_URL in .env
backend/.venv/bin/connectors serve
```

On start, `connectors serve` applies Alembic migrations. `connectors migrate` applies the same pending migrations and exits. `GET /api/health` reports status, version, database reachability, and worker state without authentication. The Vue app requires sign-in. If `ADMIN_EMAIL` and `ADMIN_PASSWORD` are set and no user exists, that admin is created on start; otherwise the first-run setup screen creates the first admin.

Open http://127.0.0.1:8000 for the Vue app and http://127.0.0.1:8000/docs for API docs. An agent can start at http://127.0.0.1:8000/llms.txt.

## Development

```bash
backend/.venv/bin/connectors serve --reload
cd frontend && npm run dev
```

The Vite dev server proxies `/api`, `/docs`, `/redoc`, `/openapi.json`, `/llms.txt`, and `/{connector}-integration/` to FastAPI.

## Docker

```bash
docker build -t universal-connectors .
docker run --rm -p 8000:8000 --env-file .env universal-connectors
```

## Tests

GitHub Actions runs CI on every pull request.

```bash
bash scripts/ci.sh
```

Add new tests under `tests/`. CI runs that pytest suite on each pull request. It then runs the project suite in `scripts/test.sh`: ruff, mypy and pytest for the backend, and eslint, vue-tsc and Vitest for the frontend.

```bash
bash scripts/test.sh            # everything
bash scripts/test.sh backend    # ruff, mypy, pytest
bash scripts/test.sh frontend   # eslint, vue-tsc, Vitest
```

A backend test fails if it connects to any host other than localhost or the test database, also when the call runs in a background thread. Mock outside services instead. The guard is the `network_guard` fixture in `backend/tests/conftest.py`. It does not cover programs that a test starts.

The project suite starts `postgres:16` with Docker. To use a server that is already running, set `TEST_DATABASE_URL` to a throwaway database: the tests drop everything in it. To run without Docker, set `TEST_POSTGRES_BIN` to the `bin` directory of a local Postgres 16 or later. The Docker image test always needs Docker.
