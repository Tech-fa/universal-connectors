# Idempotency-Key

A write that accepts `Idempotency-Key` can be retried. The same caller, method, path, key and body within 24 hours get the first answer, and the work runs once. See [`backend/app/idempotency.py`](../../backend/app/idempotency.py).

The header is optional. A write without it runs every time.

## Who the key belongs to

A key belongs to the caller, the HTTP method and the path. Two callers may use the same key text. An API key is one caller. A signed-in admin is one caller. The path has no query string.

The body is hashed as the raw bytes that arrived. A different body with the same key is 409 `idempotency_key_reused`. While the first request is still running, a second copy is 409 `idempotency_in_progress`. See [Errors](api-responses.md#codes).

## What is stored

The process stores the key, the body hash, and the answer for 24 hours. The stored answer is the status, the body and the content type. A replay returns that status and body. The replay still gets its own `X-Request-Id`. Only a write that claimed an `Idempotency-Key` has its answer held while it is sent. Other answers, including streamed downloads, are not kept in memory.

An answer that says the work did not run and may be tried again is not stored, so the same key can run the work later. That covers status 500 or higher, 429 `rate_limited`, 409 `integration_disconnected`, `integration_paused` and `integration_not_ready`, and 403 `provider_scope_missing`. A 409 `conflict` stays stored, because the work may already have run. A Gmail send that Gmail did not confirm answers `conflict` and tells the caller to check Sent first.

A daily job deletes rows older than 24 hours. A key used after that runs as a new request. See [What runs by itself](background.md).

## Which writes accept the header

A write accepts the header when its route depends on `require_idempotency`. Core routes and connector routes use the same dependency. A connector imports it from [`backend/app/kit/`](../../backend/app/kit/__init__.py).

These management writes accept it:

- `POST /api/integrations`
- `PATCH /api/integrations/{id}`
- `POST /api/integrations/{id}/test`
- `POST /api/integrations/{id}/pause`
- `POST /api/integrations/{id}/resume`
- `POST /api/integrations/{id}/sync`
- `POST /api/integrations/{id}/connect`
- `DELETE /api/integrations/{id}`
- `POST /api/keys/{id}/revoke`

These writes return a secret, so they refuse the header with 400 `invalid_request` and do not store an answer:

- `POST /api/keys`
- `POST /api/keys/{id}/rotate`

The test fake connector has `POST /demo-integration/{integration_id}/send`, which accepts the header. The Google Calendar and QuickBooks Online connectors have no write calls. See [Connectors](connectors.md).

Every Gmail write accepts `Idempotency-Key`: send, reply, reply-all, forward, draft create, update, delete and send, modify, mark-read, mark-unread, archive, star, unstar, trash, untrash, and label create, rename and delete. The same key and body send one email.
