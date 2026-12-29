# Connectors

This install ships the Gmail connector. `CONNECTORS` in [`backend/app/connectors/registry.py`](../../backend/app/connectors/registry.py) lists `app.connectors.gmail`, so `GET /api/connectors` returns Gmail. The setup guide is [`backend/app/connectors/gmail/README.md`](../../backend/app/connectors/gmail/README.md).

The folders under [`backend/tests/fakes/connectors/`](../../backend/tests/fakes/connectors/) are test doubles. They are not loaded in a normal start.

## What a connector would declare

A connector package must declare a slug, name, description, icon, form, resource types, router, jobs, and a connection test. It may also declare `workflows` for the [agent guide](api-docs.md#agent-guide): each workflow has a name and steps, and each step names an OpenAPI operation id. A slug is lowercase words joined by single hyphens. A resource type names its JSON Schema, the fields that may be filtered, and the text fields that may be searched. Each job has a type, a handler, a kind (`backfill`, `incremental`, or `subscription_renewal`), and a schedule, a trigger, or both. A connector that uses OAuth also declares `oauth` with authorize, token, and revoke addresses, scopes, extra parameters, and PKCE. If the module defines `oauth_scopes(settings)`, connect uses those scopes for the saved form instead of the static list. A connector may declare `on_delete`, a function with no arguments. The delete job calls it so the connector can end a provider subscription. During that call, `kit.vault` and `kit.oauth` are bound to the integration being deleted. See [`backend/app/connectors/base.py`](../../backend/app/connectors/base.py), [`backend/app/oauth.py`](../../backend/app/oauth.py), and [What runs by itself](background.md).

The form may use these field types: text, secret, textarea, number, boolean, select, multi-select, date, json-file. See [`backend/app/connectors/base.py`](../../backend/app/connectors/base.py).

A connector may import only [`backend/app/kit/`](../../backend/app/kit/__init__.py) and its own package. [`backend/tests/test_connector_isolation.py`](../../backend/tests/test_connector_isolation.py) fails if it imports another `app` module or another connector.

## What the kit can do today

| Kit piece | Behaviour now |
| --- | --- |
| `http` | Makes an HTTP call and retries up to three times on 429 or 5xx. See [`backend/app/kit/http.py`](../../backend/app/kit/http.py). |
| `jobs.enqueue` | Writes a job to the queue. See [`backend/app/kit/jobs.py`](../../backend/app/kit/jobs.py). |
| `jobs.schedule` | Writes a job to run at a chosen time. See [`backend/app/kit/jobs.py`](../../backend/app/kit/jobs.py). |
| `jobs.job_context` | The connector job that is running now: integration, resource, and mode. |
| `jobs.get_position` / `jobs.save_position` | Read and write the sync position for this integration and resource. Save only after the records are written. |
| `jobs.commit_progress` | Write records and the sync position in one transaction. |
| `vault` | Reads, writes, and deletes named secrets for the current integration. Values are encrypted at rest. See [`backend/app/kit/vault.py`](../../backend/app/kit/vault.py) and [`backend/app/vault.py`](../../backend/app/vault.py). |
| `store` | Upserts, reads, soft-deletes, lists, and searches stored records. See [`backend/app/kit/store.py`](../../backend/app/kit/store.py) and [Stored records](records.md). |
| `oauth` | Builds a consent URL, exchanges a code, refreshes tokens, and returns a fresh access token for the current integration. Delete revokes the stored token at the provider's revoke address. See [`backend/app/kit/oauth.py`](../../backend/app/kit/oauth.py) and [Integrations](integrations.md). |
| `errors` | Shared error types a connector can raise, including `RateLimitError` with a retry time. See [`backend/app/kit/errors.py`](../../backend/app/kit/errors.py). |
| `endpoint_docs` | Describes an endpoint for the [API documentation](api-docs.md). See [`backend/app/endpoint_docs.py`](../../backend/app/endpoint_docs.py). |
| `require_idempotency` | Route dependency that honours `Idempotency-Key` on a write. See [`backend/app/idempotency.py`](../../backend/app/idempotency.py) and [Idempotency-Key](idempotency.md). |

## What a connector would read and write

Gmail reads the connected profile after sign-in. All Gmail calls go through one client that counts quota units per account, puts interactive calls ahead of syncs, retries 429 and quota errors, and maps Google errors onto the common error shape. After the account is connected, a backfill job stores `gmail.message`, `gmail.thread` and `gmail.label` records. An incremental sync job then reads Gmail history from the saved `historyId` and applies new, deleted, and relabelled mail.

When a connector is added, the intended split is:

- It reads the settings saved on the integration, including any secret fields the form asked for. Those secret fields are decrypted for the handler.
- It may call the provider through `kit.http`.
- It may enqueue jobs through `kit.jobs`, and save sync progress with the position helpers.
- It may read a fresh OAuth access token through `kit.oauth`. The core stores those tokens in the vault and refreshes them.
- It may store named secrets such as OAuth tokens through `kit.vault`.
- It may store provider items through `kit.store`. Apps then read those items from `/{slug}-integration/{integration_id}/records/{resource}`. See [Stored records](records.md).
- Its router is served at `/{slug}-integration/{integration_id}/`. Those paths need a valid API key. Before the handler runs, the core loads the integration, answers 404 `integration_not_found` when the id is unknown, is not an integration id, or belongs to another connector, 403 when the key scopes do not cover it, and 409 `integration_not_ready`, `integration_paused`, `integration_disconnected` or `integration_deleting` when it cannot be used. For an OAuth connector the core also refreshes the access token when it expires within 5 minutes. The handler then receives the integration, its settings, and a provider client. A web session does not open these paths. The core itself answers `docs` and `openapi.json` under this prefix. See [API documentation](api-docs.md#the-docs-of-one-integration). An error the handler raises is sent in the common [error shape](api-responses.md#errors). See [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py), [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py), and [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py). The same prefix also serves the stored-record list and read-one paths.

## Access a connector asks for

Gmail asks for a name, a Google OAuth client ID, a client secret, access (read only, or read and write), labels to sync, backfill, a polling interval, and optional Pub/Sub fields. Only the client ID and client secret are required to start. The form schema includes the OAuth redirect URL to paste into Google Cloud Console. Read only requests `gmail.readonly`. Read and write requests `gmail.modify` and `gmail.send`. Connect uses `access_type=offline` and `prompt=consent`. After Google sign-in, the connection test reads the Gmail profile through the Gmail client, stores the connected address, returns the address and message count, refuses a different address on the same integration, and fails if a requested scope was not granted. When Pub/Sub fields are filled in, the test also checks the topic, the subscription, and that `gmail-api-push@system.gserviceaccount.com` may publish to the topic. A failed Pub/Sub check does not fail the integration: the result stays `ok` and carries a warning with a fix hint, and the connector polls. A refused reconnect keeps the first address and the first account's tokens, and `last_error` names both addresses or the missing scope. `GET /gmail-integration/{id}/account` returns the stored address. After connect, the backfill job reads the mailbox `historyId`, then fetches messages in batches of at most 50 within the form limits (since a date, the last N messages, or the last days; chosen labels; SPAM and TRASH left out unless those labels were chosen). Each message is stored with its thread and labels. Attachment files are not stored. The starting `historyId` is saved so a later incremental sync can catch up. Incremental sync reads `users.history.list` from that `historyId`, all pages. `messagesAdded` stores the message, `messagesDeleted` soft-deletes it, and `labelsAdded` and `labelsRemoved` update it. A message that is gone by the time it is fetched is skipped. A message moved to an excluded label is soft-deleted, and comes back if it is moved out. Threads and labels are updated to match. The new `historyId` is saved with the records in one transaction. When Gmail answers 404 because the `historyId` is too old, the job falls back to a resync. The resync lists in-scope mail without the original backfill window, stores those messages, and removes messages that are gone. The incremental job has no schedule yet. `POST /api/integrations/{id}/sync` with mode `incremental` starts it. See [`backend/app/connectors/gmail/`](../../backend/app/connectors/gmail/) and [`backend/app/connectors/gmail/README.md`](../../backend/app/connectors/gmail/README.md).

The demo fake used in tests asks for an account name, an API token, and a region. Optional fields are notes, page size, enabled, labels, start date, and a mapping file. It does not call a third-party account. Its jobs copy fake provider messages into the record store and save a sync position. See [`backend/tests/fakes/connectors/demo/__init__.py`](../../backend/tests/fakes/connectors/demo/__init__.py).

## Loading

On start, each listed package is imported. If import fails, the declaration is incomplete, or two connectors share a slug, that connector is disabled and the others still load. See [`backend/app/connectors/registry.py`](../../backend/app/connectors/registry.py).

A signed-in admin, or an API key with `read`, can list enabled connectors and open one connector's form schema. The list is in order of name and pages like every [list](api-responses.md#lists). Each catalogue entry includes `resources`, the declared resource names, and `oauth`, whether the connector uses OAuth. See [`backend/app/main.py`](../../backend/app/main.py) and [`backend/app/connectors/registry.py`](../../backend/app/connectors/registry.py). The web catalogue is at `/connectors`. See [Web app](web.md).
