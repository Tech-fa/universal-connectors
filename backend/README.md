# Universal Connectors backend

FastAPI process that serves `/api`, connector paths, API docs, and the built Vue app.

`connectors serve` migrates Postgres before accepting traffic. `connectors migrate` applies pending Alembic revisions. `GET /api/health` is unauthenticated.
