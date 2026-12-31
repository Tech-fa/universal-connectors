# Errors, request ids and paging

These rules are the same for the management API under `/api` and for connector paths `/{slug}-integration/`.

## Errors

Every error has the same JSON body. See [`backend/app/errors.py`](../../backend/app/errors.py).

```json
{
  "error": {
    "code": "scope_missing",
    "message": "The API key is missing the scope manage.",
    "hint": "Use an API key that has the scope in details.missing_scope, or ask an admin to create one.",
    "details": { "missing_scope": "manage" },
    "request_id": "0b0f5c1e-6b8e-4a53-9d43-3f1f6a2b7c8d"
  }
}
```

- `code` is a fixed word from the list below. A program should decide by this field.
- `message` says what went wrong.
- `hint` says what to do next.
- `details` holds more data when the code has any, otherwise `null`. For `validation_failed` it is a list of `{field, message}`. For `scope_missing` it is `{missing_scope}`.
- `request_id` is the id of the call.

When the server fails in a way nobody planned for, the answer is `internal_error`. It never shows the text of the exception, because that text can hold a secret. The process logs the exception.

If an error `message`, `hint` or `details` contains a secret that this request decrypted, or an `Authorization`, `X-API-Key` or `Cookie` value that this request received, that value is replaced with `[redacted]`. A hint that only names those headers is left as written. See [Logs](logs.md).

`GET /api/health` is the one exception. When the database is down it answers 503 with its usual fields, not with an error body. See [Statuses](statuses.md).

### Codes

| Code | Status | Meaning |
| --- | --- | --- |
| `invalid_request` | 400 | A value is well formed but not allowed, such as an expiry in the past or an OAuth state that is changed, expired, already used, or finished by a different signed-in user. |
| `invalid_limit` | 400 | `limit` is not from 1 to 500. |
| `invalid_invite` | 400 | The invite link was used, cancelled, replaced or changed, or has expired. |
| `invalid_cursor` | 400 | `cursor` is not one that this list returned. |
| `https_required` | 400 | An OAuth callback arrived, but `PUBLIC_URL` is not https. |
| `unauthorized` | 401 | A connector refused the call as not authenticated. |
| `invalid_api_key` | 401 | No API key was sent, or it is unknown. Also a missing web session. |
| `expired_api_key` | 401 | The API key is past its expiry. |
| `revoked_api_key` | 401 | The API key was revoked, or its rotation grace period ended. |
| `invalid_credentials` | 401 | Wrong email or password at sign-in. |
| `forbidden` | 403 | A connector refused the call as not allowed. |
| `invalid_csrf_token` | 403 | A write with a web session has no valid `X-CSRF-Token`. |
| `scope_missing` | 403 | The API key lacks a scope. |
| `provider_scope_missing` | 403 | The provider did not grant a scope the connector needs. `details.missing_scope` names the scope to add. |
| `not_found` | 404 | No such path. |
| `api_key_not_found` | 404 | No API key of this admin has this id. |
| `connector_not_found` | 404 | No enabled connector has this slug. |
| `integration_not_found` | 404 | No integration has this id, or it belongs to another connector. |
| `method_not_allowed` | 405 | The path exists, but not with this HTTP method. |
| `person_not_found` | 404 | Nobody has this id. |
| `conflict` | 409 | A connector refused the call because of the current state, or the invited email has an account. |
| `idempotency_key_reused` | 409 | The same Idempotency-Key was sent with a different body. |
| `idempotency_in_progress` | 409 | A request with this Idempotency-Key is still running. |
| `integration_paused` | 409 | The integration is paused. |
| `integration_not_ready` | 409 | The integration is a draft or is waiting for OAuth consent. |
| `integration_disconnected` | 409 | The integration is disconnected. |
| `integration_deleting` | 409 | The integration is being deleted. |
| `last_admin` | 409 | The only account cannot be removed. |
| `setup_already_complete` | 409 | The first admin already exists. |
| `validation_failed` | 422 | Fields are missing or have the wrong type. |
| `payload_too_large` | 413 | The finished Gmail message is larger than 25 MB. |
| `rate_limited` | 429 | Too many calls, such as failed sign-ins or a Gmail, Google Calendar or GitHub rate limit. The answer includes `Retry-After`. |
| `internal_error` | 500 | The server failed. |
| `service_unavailable` | 503 | The service is not ready, such as when the web app was not built, or a provider did not answer. |

When a connector raises a plain HTTP error, the status stays as the connector set it, and the code is the general one for that status. Another 4xx status gets `invalid_request`, and another 5xx status gets `internal_error`.

## Request ids

Every response has an `X-Request-Id` header, also for the web app and the API docs. An error body repeats the id as `request_id`, and the [API call log](call-log.md) stores it.

A caller may choose the id by sending `X-Request-Id`. A new id is made if that header is missing, is longer than 128 characters, has characters other than letters, digits, `.`, `_`, `:` and `-`, or holds an API key. See [`backend/app/request_id.py`](../../backend/app/request_id.py).

## Lists

Every list endpoint pages the same way. See [`backend/app/pagination.py`](../../backend/app/pagination.py).

- `limit` is the number of items per page, 1 to 500. The default is 50.
- `cursor` is the `next_cursor` of the page before. Leave it out for the first page.
- The answer is `{ "items": [...], "next_cursor": "..." }`. `next_cursor` is `null` on the last page.

A limit out of range or a bad cursor is refused with 400. A limit that is not a whole number is 422 `validation_failed`.

A cursor marks the last item that was sent. Items added or removed between two calls do not make the next page repeat or skip others. Send the same filters with every page.

| List | Order |
| --- | --- |
| `GET /api/keys` | Newest first. |
| `GET /api/call-log` | Newest first. |
| `GET /api/connectors` | By name. |
| `GET /api/integrations` | Newest first. |
| `GET /api/integrations/{id}/sync-runs` | Newest first. |
| `GET /api/integrations/{id}/activity` | Newest first. |
| `GET /api/integrations/{id}/resources` | By resource name. |
| `GET /api/integrations/{id}/records/{resource}` | `updated_at` then `id`, newest first. `changed_since` is oldest first. `sort` may name a declared field that is not a string list. |
| `GET /{slug}-integration/{id}/records/{resource}` | `updated_at` then `id`, newest first. `changed_since` is oldest first. `sort` may name a declared field that is not a string list. |
| `GET /gmail-integration/{id}/messages` | Stored messages, `updated_at` then `id`, newest first. |
| `GET /gmail-integration/{id}/threads` | Stored threads, `updated_at` then `id`, newest first. |
| `GET /gmail-integration/{id}/labels` | Stored labels, `updated_at` then `id`, newest first. |
| `GET /gmail-integration/{id}/search` | Live Gmail search results, in the order Gmail returns. `cursor` is Gmail's page token. |
| `GET /gmail-integration/{id}/drafts` | Live Gmail drafts, in the order Gmail returns. `cursor` is Gmail's page token. |
| `GET /google-calendar-integration/{id}/calendars` | Stored calendars, by name. |
| `GET /google-calendar-integration/{id}/events` | Stored events, `start` then `id`, earliest first. |
| `GET /github-integration/{id}/issues`, `.../pull-requests` | Stored issues or pull requests, `updatedAt` then `id`, last changed first. `sort` changes the order. |
| `GET /github-integration/{id}/comments` | Stored comments, `createdAt` then `id`, oldest first. `sort` changes the order. |
| `GET /github-integration/{id}/repositories`, `.../releases` | Stored repositories by name, and releases, newest first. |
