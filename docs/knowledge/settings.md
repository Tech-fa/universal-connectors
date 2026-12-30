# Settings and environment variables

The process reads these names from the environment. A `.env` file in the current directory or the repository root is used when the process environment does not set the name. See [`backend/app/settings.py`](../../backend/app/settings.py) and [`.env.example`](../../.env.example). This page does not hold secret values.

Compose also reads `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and `APP_PORT` from `.env`. It sets the app `DATABASE_URL` so the process reaches Postgres at host `db`. Those four names are not read by the app itself. See [Deployment](deployment.md) and [`docker-compose.yml`](../../docker-compose.yml).

## Required to start

| Name | What it does |
| --- | --- |
| `DATABASE_URL` | Postgres URL. Schemes `postgres`, `postgresql`, and `postgresql+…` are accepted. See [`backend/app/settings.py`](../../backend/app/settings.py) and [`backend/app/db.py`](../../backend/app/db.py). |
| `MASTER_KEYS` | One or more comma-separated standard-base64 keys. Each key must decode to 32 bytes. The first key encrypts. Every listed key can decrypt. The process refuses to start without a valid value. `connectors rotate-keys` re-wraps every integration data key with the first key so an old key can be removed. See [`backend/app/settings.py`](../../backend/app/settings.py), [`backend/app/vault.py`](../../backend/app/vault.py), and [`backend/app/cli.py`](../../backend/app/cli.py). |
| `PUBLIC_URL` | Absolute `http` or `https` URL of this install. Used for the Secure cookie flag, HSTS, the OAuth HTTPS check, the OAuth redirect address `PUBLIC_URL` + `/api/oauth/callback`, the base URL in the [agent guide](api-docs.md#agent-guide), the origin whose pages may call the [MCP endpoint](mcp.md), and the first step of the [first-run checklist](web.md#first-run-checklist). See [`backend/app/settings.py`](../../backend/app/settings.py), [`backend/app/auth/service.py`](../../backend/app/auth/service.py), [`backend/app/security_headers.py`](../../backend/app/security_headers.py), [`backend/app/oauth.py`](../../backend/app/oauth.py), and [`backend/app/agent_guide.py`](../../backend/app/agent_guide.py). |

## Optional

| Name | Default | What it does |
| --- | --- | --- |
| `ADMIN_EMAIL` | empty | With `ADMIN_PASSWORD`, creates the first admin on start if no user exists. If one of the pair is set, the other must be set. See [`backend/app/settings.py`](../../backend/app/settings.py) and [`backend/app/auth/service.py`](../../backend/app/auth/service.py). |
| `ADMIN_PASSWORD` | empty | Password for that first admin. |
| `PORT` | `8000` | Listen port, 1 to 65535. `--port` on `connectors serve` overrides it. See [`backend/app/cli.py`](../../backend/app/cli.py). |
| `LOG_LEVEL` | `INFO` | One of `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`. Logs are JSON lines on stdout. See [Logs](logs.md). |
| `CORS_ORIGINS` | empty | Comma-separated browser origins allowed to call the API with credentials. They may also call the [MCP endpoint](mcp.md). Empty means same-origin only. `*` is refused. |
| `TRUSTED_PROXIES` | empty | Comma-separated proxy IP addresses or CIDR ranges whose forwarded headers are trusted. |
| `CALL_LOG_RETENTION_DAYS` | `30` | Days to keep [API call log](call-log.md) rows, 1 to 3650. See [`backend/app/call_log/retention.py`](../../backend/app/call_log/retention.py). |
| `ALLOW_PRIVATE_WEBHOOKS` | `false` | `true` lets the [alert](alerts.md#the-address) address and [webhooks](webhooks.md#the-address) use `http` and private addresses, for a receiver on the same network. See [`backend/app/outbound.py`](../../backend/app/outbound.py). |

## Development and tests

These names are not read by the running app.

| Name | What it does |
| --- | --- |
| `CONNECTORS_BACKEND_URL` | Vite proxy target. Default `http://127.0.0.1:8000`. See [`frontend/vite.config.ts`](../../frontend/vite.config.ts). |
| `TEST_DATABASE_URL` | Postgres URL of a server that is already running, used by the backend tests instead of starting one. The tests drop every table in it, so use a throwaway database. CI sets it to its Postgres 16 service. A few tests still start their own Postgres. See [`backend/tests/conftest.py`](../../backend/tests/conftest.py) and [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml). |
| `TEST_POSTGRES_BIN` | Directory of local Postgres 16+ binaries so database tests can run without Docker. See [`backend/tests/conftest.py`](../../backend/tests/conftest.py). |
| `TRUN_WORKSPACE` | When set, test Postgres containers are labelled `trun.workspace` with this value. See [`backend/tests/conftest.py`](../../backend/tests/conftest.py) and [`backend/tests/test_docker_image.py`](../../backend/tests/test_docker_image.py). |
