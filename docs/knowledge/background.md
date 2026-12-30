# What runs by itself

When `connectors serve` starts, the process does this without a person clicking anything. See the lifespan in [`backend/app/main.py`](../../backend/app/main.py) and [`backend/app/cli.py`](../../backend/app/cli.py).

1. It loads settings. A missing or invalid required setting stops the process. See [`backend/app/settings.py`](../../backend/app/settings.py).
2. It applies pending database migrations. See [`backend/app/db.py`](../../backend/app/db.py). `connectors migrate` does the same and then exits.
3. It creates the first admin if `ADMIN_EMAIL` and `ADMIN_PASSWORD` are set and no user exists. See [`backend/app/auth/service.py`](../../backend/app/auth/service.py).
4. It loads the connector list. A broken connector is disabled; the process stays up. See [`backend/app/connectors/registry.py`](../../backend/app/connectors/registry.py).
5. It mounts each enabled connector router at `/{slug}-integration/{integration_id}/`. See [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py).
6. It queues the API call log clean-up, unless a run is already waiting. See [`backend/app/call_log/retention.py`](../../backend/app/call_log/retention.py).
7. It queues the Idempotency-Key clean-up, unless a run is already waiting. See [`backend/app/idempotency.py`](../../backend/app/idempotency.py).
8. It queues the clean-up of finished sync runs and jobs, unless a run is already waiting. See [`backend/app/jobs/retention.py`](../../backend/app/jobs/retention.py).
9. It starts one background thread named `job-worker`. See [`backend/app/jobs/worker.py`](../../backend/app/jobs/worker.py).
10. It calls each enabled connector's `start` hook when one is declared. Gmail starts a loop that polls and renews mailbox watches, and one listener thread for each Pub/Sub subscription in use. See [`backend/app/connectors/gmail/watch.py`](../../backend/app/connectors/gmail/watch.py) and [`backend/app/connectors/gmail/pubsub.py`](../../backend/app/connectors/gmail/pubsub.py).

When the process stops, it calls each connector's `stop` hook, then asks that worker to stop and waits up to five seconds.

## Job worker

The worker looks for a queued job whose `run_at` time has arrived. It takes the oldest due job, marks it running, and adds one to its attempt count. See `claim_due_job` in [`backend/app/jobs/worker.py`](../../backend/app/jobs/worker.py).

If no job is due, it waits a quarter of a second and looks again.

On start, and after a worker error, any job still marked running is put back to queued so it can run again. See `requeue_interrupted_jobs` in [`backend/app/jobs/worker.py`](../../backend/app/jobs/worker.py). Each worker loop also recovers connector runs: a queued or running run whose worker job is gone is given a new job, a failed run with no later try is retried, a rate-limit failure is queued again with the same try number, and after the fifth failure the integration is moved to `error`. A finished run is not executed again. See `recover_connector_runs` in [`backend/app/jobs/connector_jobs.py`](../../backend/app/jobs/connector_jobs.py).

There are seven built-in job types, `test`, `call_log.retention`, `idempotency.retention`, `jobs.retention`, `integration.delete`, `alerts.deliver` and `webhooks.deliver`. `test` copies the payload, optionally sleeps, and sets `ran` to true. See [`backend/app/jobs/handlers.py`](../../backend/app/jobs/handlers.py). An unknown type is marked failed.

`integration.delete` finishes a delete that `DELETE /api/integrations/{id}` accepted. It stops any remaining jobs for that integration, calls the connector `on_delete` hook, revokes the OAuth token, and deletes the stored rows. A provider step is tried 3 times. If it still fails, local data is deleted anyway and the log names the failed step. See [`backend/app/integrations/delete.py`](../../backend/app/integrations/delete.py) and [Integrations](integrations.md).

`alerts.deliver` sends one alert or recovery message, and queues the next try when the receiver does not accept it. See [`backend/app/alerts/incidents.py`](../../backend/app/alerts/incidents.py) and [Alerts](alerts.md).

`webhooks.deliver` sends the events that wait for one webhook, for about 5 seconds, and then lets other jobs run before it goes on. After a failure it queues the next try. See [`backend/app/webhooks/deliver.py`](../../backend/app/webhooks/deliver.py) and [Webhooks](webhooks.md).

Each enabled connector job is also registered with the worker. See [`backend/app/jobs/connector_jobs.py`](../../backend/app/jobs/connector_jobs.py) and [`backend/app/connectors/registry.py`](../../backend/app/connectors/registry.py).

If the handler raises, the job is marked failed and the error text is stored, with secrets replaced by `[redacted]`. If the result cannot be saved, the job is marked failed with the error type. If the database is down while saving, the worker retries until the database answers or the process is stopping. See [`backend/app/jobs/worker.py`](../../backend/app/jobs/worker.py) and [Logs](logs.md).

`enqueue` writes a queued job. `schedule` in [`backend/app/jobs/queue.py`](../../backend/app/jobs/queue.py) is the same write with a chosen `run_at`. Connector code calls `kit.jobs.enqueue` or `kit.jobs.schedule`. See [`backend/app/kit/jobs.py`](../../backend/app/kit/jobs.py).

`call_log.retention`, `idempotency.retention` and `jobs.retention` are the repeating jobs. Each run first queues the next one for a day later, then deletes old rows. `call_log.retention` deletes [API call log](call-log.md) rows older than `CALL_LOG_RETENTION_DAYS`. `idempotency.retention` deletes [Idempotency-Key](idempotency.md) rows older than 24 hours. `jobs.retention` deletes `sync_runs` and `jobs` rows that finished more than 7 days ago, and [webhook](webhooks.md#delivery) events older than that which were delivered or whose webhook is off. It keeps the latest finished run of each job type for each integration, however old, because scheduling and recovery read it. It never deletes a queued or running row. If the next run could not be queued because the database was down, the runs continue after the next start. See [`backend/app/call_log/retention.py`](../../backend/app/call_log/retention.py), [`backend/app/idempotency.py`](../../backend/app/idempotency.py) and [`backend/app/jobs/retention.py`](../../backend/app/jobs/retention.py). There is no cron.

## Connector jobs

A connector declares each job with a kind (`backfill`, `incremental`, or `subscription_renewal`), an optional resource, and a schedule, a trigger, or both. A schedule is a duration such as `15m` or `1h`, or a number of seconds. See [`backend/app/connectors/base.py`](../../backend/app/connectors/base.py).

The worker queues a scheduled job when its interval has passed since the last finished run, or since the integration was last updated if it has never run. A job whose trigger is `connect` is queued once, the first time the integration is `active` or `error` and that job has never finished. Jobs run for `active` integrations, and for integrations in `error` so they can recover. A paused, draft, connecting, disconnected, or deleting integration does not start jobs. A job that is already running when delete starts is allowed to finish, and it is not retried. Only one run of each job type is queued or running for an integration at a time. See [`backend/app/jobs/connector_jobs.py`](../../backend/app/jobs/connector_jobs.py).

Each try is a row in `sync_runs`: start, end, status, records added, updated and deleted, and the error. Only one queued or running row of each job type is allowed per integration. A failed try retries with waits of 1, 2, 4 and 8 minutes, at most 5 tries. After the fifth failure the integration moves to `error` with the reason. A provider rate limit (`RateLimitError` with a retry time) pauses that integration's jobs until that time. See [Statuses](statuses.md).

The sync position for an integration and resource lives in `sync_state`. A connector reads and writes it with `kit.jobs.get_position` and `kit.jobs.save_position`, and must save it only after the records for that page are written. `kit.jobs.commit_progress` writes records and the position in one transaction. A full resync marks stored records the job did not see as deleted. An incremental job that falls back to reading everything calls `kit.jobs.begin_full_load`, so that [webhooks](webhooks.md) are not told about every record. See [`backend/app/kit/jobs.py`](../../backend/app/kit/jobs.py) and [Stored records](records.md).

`POST /api/integrations/{id}/sync` with `{resource, mode}` starts a run now. `mode` is `incremental` or `full`. The call needs `manage` and answers 202 with the run id. See [Integrations](integrations.md).

The Google Calendar sync has a schedule of 5 minutes, so the worker queues it like any scheduled job. The first run of each UTC day reads every synced calendar in full. See [Connectors](connectors.md#google-calendar).

The QuickBooks Online sync has a schedule of 15 minutes. Once a day it also reads every customer, vendor, item and account in full, for their balances. See [Connectors](connectors.md#quickbooks-online).

Gmail also queues incremental syncs from its own loop. Without Pub/Sub, that loop runs the sync every polling interval. With a healthy watch and a working pull, a Pub/Sub notification queues the sync and polling becomes an hourly catch-up. A failed watch, a missing pull subscription, or a failed pull returns polling to the form interval. Pub/Sub holds a pull open while there is nothing to deliver, so an idle subscription is not a failure and does not hold up polling. If one Gmail integration's secrets cannot be decrypted, that loop skips only that integration, writes a warning on it, and keeps polling the others. The warning is written once until the secrets can be read again. See [Connectors](connectors.md).

## Other automatic checks

Every API call is recorded in the [API call log](call-log.md).

Every response gets security headers. When `PUBLIC_URL` is https, the response also gets Strict-Transport-Security. See [`backend/app/security_headers.py`](../../backend/app/security_headers.py).

A browser origin listed in `CORS_ORIGINS` may call the app with credentials. Allowed request headers include `Authorization`, `X-API-Key`, `X-CSRF-Token`, and `Idempotency-Key`. An empty list means same-origin only. A `*` origin is refused at startup. See [`backend/app/settings.py`](../../backend/app/settings.py) and [`backend/app/security_headers.py`](../../backend/app/security_headers.py).

If the request comes from an address in `TRUSTED_PROXIES`, the process trusts `X-Forwarded-For` and `X-Forwarded-Proto`. See [`backend/app/security_headers.py`](../../backend/app/security_headers.py). Uvicorn is also told to accept forwarded headers only from those addresses. See [`backend/app/cli.py`](../../backend/app/cli.py).

OAuth callback paths (`/api/oauth/callback`, `/oauth/callback` and `/{slug}-integration/oauth/callback`) are refused unless `PUBLIC_URL` is https, or http on localhost. See [`backend/app/security_headers.py`](../../backend/app/security_headers.py). After that check, `GET /api/oauth/callback` is public and accepts a state made by a session or by an API key. A connector callback still needs a valid API key. Connector routers are mounted under `/{slug}-integration/{integration_id}/`, so a callback path that is not a connector route still answers "Not Found". See [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py), [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py), and [`backend/app/main.py`](../../backend/app/main.py).
