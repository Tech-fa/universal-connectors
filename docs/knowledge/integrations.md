# Integrations

An integration is one saved set of settings for one connector. A new integration is stored with status `active`. See [`backend/app/integrations/models.py`](../../backend/app/integrations/models.py).

A signed-in admin, or an API key with `manage` and reach to that connector, saves settings with `POST /api/integrations`. The body names the connector and the settings object. A key limited to integration ids cannot create a new integration. The save and `POST /api/integrations/{id}/test` accept `Idempotency-Key`. See [`backend/app/main.py`](../../backend/app/main.py), [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py), [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py), and [Idempotency-Key](idempotency.md).

If the connector is not enabled, the save is refused with 404 `connector_not_found`. Settings that the database cannot store are refused with 422 `validation_failed`.

Fields marked secret on the connector form are encrypted before they are stored. Each integration has its own random data key. That data key is itself encrypted with the first key in `MASTER_KEYS`. The integration id is bound as associated data, so ciphertext copied onto another integration does not decrypt. Non-secret settings stay as JSON on the integration row. Connector handlers and the connection test receive the decrypted secret values in memory. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py), [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py), [`backend/app/vault.py`](../../backend/app/vault.py), and [`backend/app/kit/vault.py`](../../backend/app/kit/vault.py).

A migration encrypts secret fields that were already saved as plain JSON. See [`backend/alembic/versions/0008_integration_secrets.py`](../../backend/alembic/versions/0008_integration_secrets.py).

A paused or disconnected integration cannot be used on `/{slug}-integration/{integration_id}/`. Those calls return 409. See [Statuses](statuses.md).

After the save, the connector's connection test runs with a copy of those settings. The result is stored on the integration and returned in the save response, together with the settings. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py) and [`backend/app/connectors/connection.py`](../../backend/app/connectors/connection.py).

`POST /api/integrations/{id}/test` runs the same test again for a saved integration. The caller needs `manage` and reach to that integration. See [`backend/app/main.py`](../../backend/app/main.py) and [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py).

If the connector's test raises, the API does not return the exception text, because that text can contain a token. It returns the error type instead. See [`backend/app/connectors/connection.py`](../../backend/app/connectors/connection.py).

A test result is written only if the integration's settings have not been saved again in the meantime. See `_test_and_store` in [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py).

There is no list or get endpoint for integrations. The Vue app has no integrations screen. See [`frontend/src/router/index.ts`](../../frontend/src/router/index.ts).

Because this install ships no connector, a save against a real slug is refused until a connector is enabled.
