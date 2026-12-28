# Statuses

## Jobs

A job row uses one of four statuses. See [`backend/app/jobs/models.py`](../../backend/app/jobs/models.py) and [`backend/app/jobs/worker.py`](../../backend/app/jobs/worker.py).

| Status | Meaning |
| --- | --- |
| `queued` | Waiting until `run_at`. Also used when a running job is recovered after a crash or worker error. |
| `running` | The worker has claimed it. |
| `succeeded` | The handler finished. The result is stored on the job when the handler returned a payload. |
| `failed` | The handler raised, the type is unknown, or the result could not be stored. `last_error` holds the reason, with secrets replaced by `[redacted]`. |

## API keys

A key's status is computed when it is read. See `key_status` in [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

| Status | Meaning |
| --- | --- |
| `active` | Not revoked, and not past expiry. A key in a rotation grace period is still `active` until `grace_until`. |
| `expired` | `expires_at` is in the past, and the key is not already revoked. |
| `revoked` | Revoked by a person, or the rotation grace period has ended. |

## Health

`GET /api/health` returns four fields. See [`backend/app/main.py`](../../backend/app/main.py).

| Field | Meaning |
| --- | --- |
| `status` | `ok` when the database answers, otherwise `error`. The HTTP status is 200 or 503 to match. |
| `version` | The installed package version. |
| `database` | `true` when a simple query succeeds. |
| `worker` | `true` when the job worker thread is alive. |

## Connection tests

A connection test result is either `{ "ok": true }` or `{ "ok": false, "problems": [...] }`. Each problem has a field name, a message, and a hint. See [`backend/app/connectors/connection.py`](../../backend/app/connectors/connection.py).

The last result is stored on the integration as `last_test`. See [`backend/app/integrations/models.py`](../../backend/app/integrations/models.py).

## Integrations

An integration row uses one status. Only `set_status` changes it. Each change writes a row in `integration_status_history` with the old status, the new status, the time, the reason, and a fix hint. A move that is not allowed is refused and writes no row. See [`backend/app/integrations/status.py`](../../backend/app/integrations/status.py), [`backend/app/integrations/models.py`](../../backend/app/integrations/models.py), [`backend/alembic/versions/0012_integration_status_history.py`](../../backend/alembic/versions/0012_integration_status_history.py), and [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py).

| Status | Meaning |
| --- | --- |
| `draft` | The form is incomplete. Connector calls return 409 `integration_not_ready`. |
| `connecting` | The connector uses OAuth and the integration has no access token yet. Connector calls return 409 `integration_not_ready`. |
| `active` | The integration can be used. A submit whose connection test passes ends here. |
| `paused` | A user paused it. Connector calls return 409 `integration_paused`. |
| `error` | The last connection test failed. `last_error` holds the reason. Connector calls still run, so the integration can recover. |
| `disconnected` | The provider rejected the refresh token. Connector calls return 409 `integration_disconnected`. Reconnect with `POST /api/integrations/{id}/connect`; the id stays the same. |

After a submit: `connecting` when the connector uses OAuth and has no token, `active` when the test passes, and `error` when it fails. After a successful OAuth callback the connection test runs and the status becomes `active` or `error`. A callback that arrives while the integration is paused leaves it paused. `POST /api/integrations/{id}/pause` moves `active` or `error` to `paused`. `POST /api/integrations/{id}/resume` moves `paused` to `active`.

## Connectors

A connector is either enabled or disabled. A disabled connector is left out of the catalogue. The process logs why it was disabled. See [`backend/app/connectors/registry.py`](../../backend/app/connectors/registry.py).

## Setup and session

`GET /api/auth/session` reports `setup_required` when no user exists, and `signed_in` when the cookie matches a session. See [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).
