# Logs

The process writes one JSON object per line to stdout. Each line has `time`, `level`, `message`, `request_id`, `integration_id` and `job_id`. An id is empty when that line is not part of a request or a job. See [`backend/app/logging.py`](../../backend/app/logging.py).

`LOG_LEVEL` sets the lowest level that is written. See [Settings](settings.md).

A request log line carries the same id as the `X-Request-Id` header. A connector call, and a management call that names an integration, also carry `integration_id`. When that request queues a job, the job's log lines keep the same request id and integration id and add `job_id`. See [`backend/app/request_id.py`](../../backend/app/request_id.py) and [`backend/app/jobs/worker.py`](../../backend/app/jobs/worker.py).

## Redaction

A secret decrypted during a request or a job is remembered until that request or job ends. If the value then appears in a log line, an error body, or a job error, it is replaced with `[redacted]`. The same replacement is applied to `Authorization`, `X-API-Key` and `Cookie` header values, including an unquoted `Bearer` token, and to a full API key. See [`backend/app/vault.py`](../../backend/app/vault.py), [`backend/app/errors.py`](../../backend/app/errors.py) and [`backend/app/jobs/worker.py`](../../backend/app/jobs/worker.py).

The password typed at sign-in or setup is treated the same way for that request. It is stored only as an Argon2 hash. An API key is stored only as a hash and a prefix. The full key is shown once, in the create or rotate response. See [API keys](api-keys.md) and [Who may do what](access.md).

Logs are not sent to another service.

A database error in the log shows the query without its values, so search words and stored data are not in it. The package behind the [MCP endpoint](mcp.md) never logs below `INFO`, because its `DEBUG` lines hold parts of what a caller sent.
