# Universal Connectors

Self-hosted universal connector. FastAPI and Vue run as one process on one port. One install serves one organization. Every signed-in person sees every integration.

This path takes a new person from clone to a working Gmail call. Have Docker, Git, and OpenSSL ready.

## Start

```bash
git clone https://github.com/Tech-fa/universal-connectors.git
cd universal-connectors
cp .env.example .env
openssl rand -base64 32
```

Paste that value into `MASTER_KEYS` in `.env`. Set `POSTGRES_PASSWORD` to a password of letters and digits. Set `PUBLIC_URL` to the address you will open, for example `http://localhost:8000`. To skip the first-run setup screen, also set `ADMIN_EMAIL` and `ADMIN_PASSWORD`.

```bash
docker compose up --build
```

Wait until the app is healthy, then open http://localhost:8000. Sign in, or create the first admin if the setup screen appears.

`docker compose up` starts two services: `app` and `db`. Postgres 16 stays on the compose network and is not published to the host. The app applies migrations on start. `GET /api/health` reports status without authentication.

## Install on a server with Buho

[Buho](https://github.com/Tech-fa/buho) installs the published image, `techfa22/universal-connectors`, on your own server and turns on HTTPS. In Buho, choose **Add app** and this project's [`buho/`](buho/buho.json) folder, then follow the steps. It makes the database password, the master key and your first password.

Buho does not back up the app yet. Keep a copy of the database dump and of `/opt/buho/universal-connectors/.env`, which holds `MASTER_KEYS`, somewhere other than the server.

## Google setup

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Enable the **Gmail API**.
3. Configure the **OAuth consent screen**. Choose External, add your Google account as a test user, and add the scope `gmail.readonly`.
4. Create an **OAuth client ID** of type **Web application**.
5. Add this install's redirect URL: `PUBLIC_URL` plus `/api/oauth/callback`. For the default local start that is `http://localhost:8000/api/oauth/callback`.
6. Copy the client ID and client secret.

While the consent screen is in Testing, Google ends refresh tokens after 7 days. Publish the app, or reconnect when the integration becomes disconnected.

For Google Calendar, enable the **Google Calendar API** too and follow [`backend/app/connectors/google_calendar/README.md`](backend/app/connectors/google_calendar/README.md).

For GitHub, create a fine-grained personal access token and follow [`backend/app/connectors/github/README.md`](backend/app/connectors/github/README.md).

## First Gmail call

1. In the app, open **Connectors**, choose Gmail, and click **Start**.
2. Paste the client ID and client secret. Leave the other fields at their defaults. Click **Save and test**, then **Connect**.
3. Sign in with the Gmail account and approve access. The browser shows **Connected**.
4. Open **API keys**, create a key with **read**, and copy it. The full key is shown once.
5. Open the integration, copy its id from the address bar, and call Gmail:

```bash
curl -H "Authorization: Bearer YOUR_API_KEY" \
  http://localhost:8000/gmail-integration/INTEGRATION_ID/profile
```

The answer includes the connected Gmail address. More Gmail routes are in [`backend/app/connectors/gmail/README.md`](backend/app/connectors/gmail/README.md).

## Add people

Open **People** in the menu, enter an email, and send the person the link. It works once, for 7 days. Everyone is an admin. See [Who may do what](docs/knowledge/access.md#adding-a-person).

A person who lost their password gets a new one with:

```bash
docker compose exec app connectors reset-password admin@example.com
```

## Connect an AI agent

Agents that speak the [Model Context Protocol](https://modelcontextprotocol.io/), such as Claude Code and Cursor, connect to `PUBLIC_URL` plus `/mcp`. Create an API key with **read** for the agent, limited to the integrations it may see.

Claude Code:

```bash
claude mcp add --transport http universal-connectors http://localhost:8000/mcp \
  --header "Authorization: Bearer YOUR_API_KEY"
```

Cursor and other clients with a JSON file (`.cursor/mcp.json` for Cursor):

```json
{
  "mcpServers": {
    "universal-connectors": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer YOUR_API_KEY" }
    }
  }
}
```

The agent can then list integrations, see what they store, search records, and read one. It cannot change anything. See [`docs/knowledge/mcp.md`](docs/knowledge/mcp.md). An agent without MCP reads `/llms.txt` instead.

## Update

```bash
git pull
docker compose up --build -d
```

The new app container migrates the database on start. Keep the same `.env`, including `MASTER_KEYS`.

## HTTPS behind a proxy

Put TLS on a reverse proxy and forward to the app port. Then set:

- `PUBLIC_URL` to the public `https://` address
- `TRUSTED_PROXIES` to the proxy IP or CIDR
- the Google redirect URL to that `PUBLIC_URL` plus `/api/oauth/callback`

Restart with `docker compose up -d`. Cookies are marked Secure when `PUBLIC_URL` is `https`. OAuth callbacks on a public host require HTTPS.

## Back up and restore

Losing every master key makes the saved credentials unrecoverable. The database dump is not enough: keep `MASTER_KEYS` with the dump.

Back up the database and the master keys:

```bash
docker compose exec -T db pg_dump -U connectors -d connectors --format=custom > connectors.dump
cp .env connectors.env.bak
```

`connectors.env.bak` holds `MASTER_KEYS`. Store both files somewhere other than this machine.

Restore:

```bash
docker compose down -v
cp connectors.env.bak .env
docker compose up --wait db
docker compose exec -T db pg_restore -U connectors -d connectors --clean --if-exists --no-owner < connectors.dump
docker compose up -d
```

`docker compose up --wait db` starts Postgres and waits until it is healthy. Restore after that, then start the app.

Wait until http://localhost:8000/api/health reports `"status":"ok"`. Sign in and open an integration: a saved secret still shows as set.

If the dump is restored and every master key is gone, integrations stay in the database and their secrets cannot be decrypted.

## Local process, without Compose

```bash
python3.12 -m venv backend/.venv
backend/.venv/bin/pip install -e "./backend[dev]"
cd frontend && npm install && npm run build && cd ..
cp .env.example .env
# Set DATABASE_URL, MASTER_KEYS, and PUBLIC_URL in .env
backend/.venv/bin/connectors serve
```

On start, `connectors serve` applies Alembic migrations. `connectors migrate` applies the same pending migrations and exits.

## Development

```bash
backend/.venv/bin/connectors serve --reload
cd frontend && npm run dev
```

The Vite dev server proxies `/api`, `/docs`, `/redoc`, `/openapi.json`, `/llms.txt`, `/mcp`, and `/{connector}-integration/` to FastAPI.

## Tests

GitHub Actions runs CI on every pull request.

```bash
bash scripts/ci.sh
bash scripts/smoke.sh
```

Add new tests under `tests/`. CI runs that pytest suite on each pull request. It then runs the project suite in `scripts/test.sh`: ruff, mypy and pytest for the backend, and eslint, vue-tsc and Vitest for the frontend.

```bash
bash scripts/test.sh            # everything
bash scripts/test.sh backend    # ruff, mypy, pytest
bash scripts/test.sh frontend   # eslint, vue-tsc, Vitest
```

A backend test fails if it connects to any host other than localhost or the test database, also when the call runs in a background thread. Mock outside services instead. The guard is the `network_guard` fixture in `backend/tests/conftest.py`. It does not cover programs that a test starts.

The project suite starts `postgres:16` with Docker. To use a server that is already running, set `TEST_DATABASE_URL` to a throwaway database: the tests drop everything in it. To run without Docker, set `TEST_POSTGRES_BIN` to the `bin` directory of a local Postgres 16 or later. The Docker image test always needs Docker.
