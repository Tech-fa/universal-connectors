# Universal Connectors backend

FastAPI process that serves `/api`, connector paths, API docs, and the built Vue app.

`connectors serve` migrates Postgres before accepting traffic. `connectors migrate` applies pending Alembic revisions. `GET /api/health` is unauthenticated. Other management API routes require the `uc_session` cookie, and cookie-authenticated writes require the `X-CSRF-Token` header.
