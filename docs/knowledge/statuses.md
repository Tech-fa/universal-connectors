# Statuses

## Jobs

A job row uses one of four statuses. See [`backend/app/jobs/models.py`](../../backend/app/jobs/models.py) and [`backend/app/jobs/worker.py`](../../backend/app/jobs/worker.py).

| Status | Meaning |
| --- | --- |
| `queued` | Waiting until `run_at`. Also used when a running job is recovered after a crash or worker error. |
| `running` | The worker has claimed it. |
| `succeeded` | The handler finished. The result is stored on the job when the handler returned a payload. |
| `failed` | The handler raised, the type is unknown, or the result could not be stored. `last_error` holds the reason, with secrets replaced by `[redacted]`. |

## Sync runs

A connector job try is a row in `sync_runs`. See [`backend/app/jobs/models.py`](../../backend/app/jobs/models.py) and [`backend/app/jobs/connector_jobs.py`](../../backend/app/jobs/connector_jobs.py).

| Status | Meaning |
| --- | --- |
| `queued` | Waiting until the worker job's `run_at`, including a retry wait or a rate-limit pause. |
| `running` | The worker has started this try. `started_at` is set. |
| `succeeded` | The handler finished. Counts of records added, updated and deleted are stored. |
| `failed` | This try failed. `error` holds the reason, with secrets replaced by `[redacted]`. A later try may still be queued. |

## Webhook deliveries

See [Webhooks](webhooks.md) and [`backend/app/webhooks/models.py`](../../backend/app/webhooks/models.py).

| Status | Meaning |
| --- | --- |
| `queued` | Not tried yet. |
| `failed` | The latest try failed. It is tried again while the webhook is on. |
| `delivered` | The receiver answered with a 2xx status. |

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

A connection test result is either `{ "ok": true }` or `{ "ok": false, "problems": [...] }`. Each problem has a field name, a message, and a hint. A passing result may also carry extra fields the connector returns, such as the Gmail address, the message count, and Pub/Sub `warnings`. Each warning has a field name, a message, and a hint. See [`backend/app/connectors/connection.py`](../../backend/app/connectors/connection.py).

The last result is stored on the integration as `last_test`. See [`backend/app/integrations/models.py`](../../backend/app/integrations/models.py).

## Integrations

An integration row uses one status. Only `set_status` changes it. Each change writes a row in `integration_status_history` with the old status, the new status, the time, the reason, and a fix hint. A move that is not allowed is refused and writes no row. See [`backend/app/integrations/status.py`](../../backend/app/integrations/status.py), [`backend/app/integrations/models.py`](../../backend/app/integrations/models.py), [`backend/alembic/versions/0012_integration_status_history.py`](../../backend/alembic/versions/0012_integration_status_history.py), and [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py).

| Status | Meaning |
| --- | --- |
| `draft` | The form is incomplete. Connector calls return 409 `integration_not_ready`. |
| `connecting` | The connector uses OAuth and the integration has no access token yet. Connector calls return 409 `integration_not_ready`. |
| `active` | The integration can be used. A submit whose connection test passes ends here. |
| `paused` | A user paused it. Connector calls return 409 `integration_paused`. |
| `error` | The last connection test failed, or a connector job failed 5 times. `last_error` holds the reason. Connector calls still run, and scheduled jobs still run, so the integration can recover. |
| `disconnected` | The provider revoked access or rejected the refresh token. Connector calls return 409 `integration_disconnected`. Reconnect with `POST /api/integrations/{id}/connect`; the id stays the same. |
| `deleting` | A delete was accepted. Connector calls return 409 `integration_deleting`. Jobs for this integration do not start. A job then removes provider access and the stored rows. |

After a submit: `connecting` when the connector uses OAuth and has no token, `active` when the test passes, and `error` when it fails. After a successful OAuth callback the connection test runs and the status becomes `active` or `error`. A callback that arrives while the integration is paused leaves it paused. `POST /api/integrations/{id}/pause` moves `active` or `error` to `paused`. `POST /api/integrations/{id}/resume` moves `paused` to `active`. A successful sync run moves `error` back to `active`. A provider rate limit leaves the status as it is and holds the integration's jobs until the provider's retry time. `DELETE /api/integrations/{id}` moves any saved status to `deleting`. From `deleting` the row is removed; it does not move to another status.

A move to `error` or `disconnected`, and the move back to `active`, can send an [alert](alerts.md).

## Connectors

A connector is either enabled or disabled. A disabled connector is left out of the catalogue. The process logs why it was disabled. See [`backend/app/connectors/registry.py`](../../backend/app/connectors/registry.py).

## Setup and session

`GET /api/auth/session` reports `setup_required` when no user exists, and `signed_in` when the cookie matches a session. See [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).
