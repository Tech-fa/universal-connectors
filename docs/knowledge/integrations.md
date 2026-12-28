# Integrations

An integration is one configured instance of a connector. One connector can have many, for example one per account. Each integration has a UUID id used in its URLs, the connector slug, a name, a status, its non-secret settings, its encrypted secrets, created and updated times, the last sync time and the last error. A new integration is stored with status `active`. The connector of a saved integration cannot be changed. See [`backend/app/integrations/models.py`](../../backend/app/integrations/models.py).

A signed-in admin, or an API key with `manage` and reach to that connector, creates an integration with `POST /api/integrations`. The body names the connector, the settings object, and optionally a name. When the name is left out, the connector's name is stored. A key limited to integration ids cannot create a new integration. See [`backend/app/integrations/routes.py`](../../backend/app/integrations/routes.py), [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py), [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py), and [Idempotency-Key](idempotency.md).

`GET /api/integrations` lists integrations, newest first, and pages like every [list](api-responses.md#lists). It takes the filters `connector` and `status`. `GET /api/integrations/{id}` reads one. Both need `read` and reach to the integrations they return. A key limited to some ids or to one connector slug sees only those integrations. See [`backend/app/integrations/routes.py`](../../backend/app/integrations/routes.py).

`PATCH /api/integrations/{id}` changes the name, the settings, or both. It needs `manage` and reach to that integration. The create, change, and `POST /api/integrations/{id}/test` calls accept `Idempotency-Key`.

If the connector is not enabled, the save is refused with 404 `connector_not_found`. Settings that the database cannot store are refused with 422 `validation_failed`. An unknown id is 404 `integration_not_found`. A PATCH that names a different connector is 400 `invalid_request`.

Fields marked secret on the connector form are encrypted before they are stored. Each integration has its own random data key. That data key is itself encrypted with the first key in `MASTER_KEYS`. The integration id is bound as associated data, so ciphertext copied onto another integration does not decrypt. Non-secret settings stay as JSON on the integration row. Connector handlers and the connection test receive the decrypted secret values in memory. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py), [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py), [`backend/app/vault.py`](../../backend/app/vault.py), and [`backend/app/kit/vault.py`](../../backend/app/kit/vault.py).

No API answer contains a secret value. A secret field is returned as `{ "set": true }` or `{ "set": false }`. When the secret is a string of 12 characters or more, the answer also includes `last4`, the last four characters. A file secret shows only whether it is set. See [Secrets](secrets.md).

On change, a secret field that is left out or sent empty keeps its current value. Sending back the `{set, last4}` object from a read also keeps the current value. A new value replaces it. Sending `null` clears an optional secret. Changing settings re-runs the connection test and returns its result.

A migration encrypts secret fields that were already saved as plain JSON. See [`backend/alembic/versions/0008_integration_secrets.py`](../../backend/alembic/versions/0008_integration_secrets.py). A later migration adds the name, last sync time and last error. See [`backend/alembic/versions/0011_integration_fields.py`](../../backend/alembic/versions/0011_integration_fields.py).

A paused or disconnected integration cannot be used on `/{slug}-integration/{integration_id}/`. Those calls return 409. See [Statuses](statuses.md).

After the save, the connector's connection test runs with a copy of those settings. The result is stored on the integration and returned in the save response, together with the public settings. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py) and [`backend/app/connectors/connection.py`](../../backend/app/connectors/connection.py).

`POST /api/integrations/{id}/test` runs the same test again for a saved integration. The caller needs `manage` and reach to that integration. See [`backend/app/integrations/routes.py`](../../backend/app/integrations/routes.py) and [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py).

If the connector's test raises, the API does not return the exception text, because that text can contain a token. It returns the error type instead. See [`backend/app/connectors/connection.py`](../../backend/app/connectors/connection.py).

A test result is written only if the integration's settings have not been saved again in the meantime. See `_test_and_store` in [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py).

The Vue app has no integrations screen. See [`frontend/src/router/index.ts`](../../frontend/src/router/index.ts).

Because this install ships no connector, a save against a real slug is refused until a connector is enabled.
