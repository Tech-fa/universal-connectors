# API call log

Every call to `/api`, to `/{slug}-integration/` and to `/mcp` leaves one row in the `api_call_log` table, whether it succeeds, is refused, or fails. `GET /api/health` is not logged. Pages of the web app, `/docs`, `/redoc` and `/openapi.json` are not logged. Opening the docs of one integration is logged, because they are under `/{slug}-integration/`. See [`backend/app/call_log/middleware.py`](../../backend/app/call_log/middleware.py) and [`backend/app/call_log/models.py`](../../backend/app/call_log/models.py).

## What a row holds

| Field | Meaning |
| --- | --- |
| `time` | When the call arrived. |
| `key_id` | The API key that was sent. Empty for a web session, a missing key, and an unknown key. An expired or revoked key is still named. |
| `integration_id` | The integration id in the path, the id in the arguments of an MCP tool, or the new id when the call created an integration. Otherwise empty. An id in the path is stored even when no such integration exists. |
| `method`, `path` | The path has no query string. It is cut after 2048 characters. A call of an [MCP](mcp.md) tool has the path `/mcp/` plus the name of the tool. |
| `status` | The HTTP status that was sent. For a call of an MCP tool that failed, the status that belongs to the error code, although MCP sends 200. |
| `duration_ms` | Milliseconds until the response was complete. |
| `request_id` | The id sent back in the `X-Request-Id` header. See [Request ids](api-responses.md#request-ids). |

A row never holds a request or response body, a query string, or a header other than `X-Request-Id`. If an API key was typed into the path, the path shows `ck_[redacted]` in its place. If one was sent as the request id, a new id is used.

The row is written after the response is sent. If it cannot be written, the call still succeeds and the process logs an error.

## Reading the log

A signed-in admin opens the activity log at `/activity`. It shows the 100 newest calls and filters them by key, integration id, and status. See [`frontend/src/pages/ActivityPage.vue`](../../frontend/src/pages/ActivityPage.vue).

`GET /api/call-log` returns the same rows, newest first. It takes the filters `key_id`, `integration_id`, and `status`. Filters given together must all match. It pages with `limit` and `cursor` like every [list](api-responses.md#lists). See [`backend/app/call_log/routes.py`](../../backend/app/call_log/routes.py).

`GET /api/integrations/{id}/activity?kind=calls` returns the same rows for one integration. It needs `read` and reach to that integration, so a key limited to that integration can read its calls without `integrations: all`. See [Integrations](integrations.md).

The log covers every key and integration, so an API key needs `read` and `integrations: all` to read it.

## How long rows are kept

Rows are kept for 30 days. `CALL_LOG_RETENTION_DAYS` changes that. A job deletes older rows when the process starts and then once a day. Deleting an integration does not remove its call-log rows. The time of the first successful call with an API key is kept for the [first-run checklist](web.md#first-run-checklist) once the checklist has seen it. See [What runs by itself](background.md) and [`backend/app/call_log/retention.py`](../../backend/app/call_log/retention.py).
