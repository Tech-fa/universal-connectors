# Integrations

An integration is one configured instance of a connector. One connector can have many, for example one per account. Each integration has a UUID id used in its URLs, the connector slug, a name, a status, its non-secret settings, its encrypted secrets, created and updated times, the last sync time and the last error. The connector of a saved integration cannot be changed. See [`backend/app/integrations/models.py`](../../backend/app/integrations/models.py) and [Statuses](statuses.md).

A signed-in admin, or an API key with `manage` and reach to that connector, creates an integration with `POST /api/integrations`. The body names the connector, the settings object, and optionally a name. When the name is left out, the connector's name is stored. Send `draft: true` to save a form that is still missing required fields. A later `draft: true` change is accepted only while the integration is still a draft. A key limited to integration ids cannot create a new integration. See [`backend/app/integrations/routes.py`](../../backend/app/integrations/routes.py), [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py), [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py), and [Idempotency-Key](idempotency.md).

`GET /api/integrations` lists integrations, newest first, and pages like every [list](api-responses.md#lists). It takes the filters `connector` and `status`. `GET /api/integrations/{id}` reads one. Both need `read` and reach to the integrations they return. A key limited to some ids or to one connector slug sees only those integrations. See [`backend/app/integrations/routes.py`](../../backend/app/integrations/routes.py).

`PATCH /api/integrations/{id}` changes the name, the settings, or both. It needs `manage` and reach to that integration. The create, change, test, pause, resume, and connect calls accept `Idempotency-Key`.

The server checks settings against the connector form. A submit needs every required field. A draft may leave required fields empty. A value that is filled in is still checked for type, length, pattern, range, and listed options. Each problem is one entry in the 422 `validation_failed` details. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py).

If the connector is not enabled, the save is refused with 404 `connector_not_found`. Settings that the database cannot store are refused with 422 `validation_failed`. An unknown id is 404 `integration_not_found`. A PATCH that names a different connector is 400 `invalid_request`.

Fields marked secret on the connector form are encrypted before they are stored. Each integration has its own random data key. That data key is itself encrypted with the first key in `MASTER_KEYS`. The integration id is bound as associated data, so ciphertext copied onto another integration does not decrypt. Non-secret settings stay as JSON on the integration row. Connector handlers and the connection test receive the decrypted secret values in memory. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py), [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py), [`backend/app/vault.py`](../../backend/app/vault.py), and [`backend/app/kit/vault.py`](../../backend/app/kit/vault.py).

No API answer contains a secret value. A secret field is returned as `{ "set": true }` or `{ "set": false }`. When the secret is a string of 12 characters or more, the answer also includes `last4`, the last four characters. A file secret shows only whether it is set. See [Secrets](secrets.md).

On change, a secret field that is left out or sent empty keeps its current value. Sending back the `{set, last4}` object from a read also keeps the current value. A new value replaces it. Sending `null` clears an optional secret. Changing settings on a submit re-runs the connection test and returns its result. A draft change does not.

A migration encrypts secret fields that were already saved as plain JSON. See [`backend/alembic/versions/0008_integration_secrets.py`](../../backend/alembic/versions/0008_integration_secrets.py). A later migration adds the name, last sync time and last error. See [`backend/alembic/versions/0011_integration_fields.py`](../../backend/alembic/versions/0011_integration_fields.py).

A draft, connecting, paused, or disconnected integration cannot be used on `/{slug}-integration/{integration_id}/`. Those calls return 409. An integration in `error` stays callable. See [Statuses](statuses.md).

`POST /api/integrations/{id}/pause` pauses an active or error integration. `POST /api/integrations/{id}/resume` puts a paused integration back to `active`. Both need `manage` and reach to that integration.

After a submit, the connector's connection test runs with a copy of those settings, unless the connector uses OAuth and the integration has no access token yet. A draft save does not run the test. The result is stored on the integration and returned in the save response, together with the public settings. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py) and [`backend/app/connectors/connection.py`](../../backend/app/connectors/connection.py).

A connector that declares OAuth gets a connect flow with no connector code of its own. The declaration names the authorize, token, and revoke addresses, the scopes, extra authorize parameters, and whether PKCE is used. Client id and client secret come from the integration form fields `client_id` and `client_secret`, unless the declaration names other fields. The connector form schema includes `x-ui.redirect_url`, which is `PUBLIC_URL` plus `/api/oauth/callback`, so the form can show the address to paste into the provider console. See [`backend/app/connectors/base.py`](../../backend/app/connectors/base.py) and [`backend/app/connectors/registry.py`](../../backend/app/connectors/registry.py).

`POST /api/integrations/{id}/connect` needs `manage` and reach to that integration. It is refused for a draft or a paused integration, and for a connector that does not declare OAuth. The answer is `{ "authorization_url", "redirect_url" }`. The authorization URL carries a signed `state` tied to the integration and the signed-in user. The state works once and lasts 10 minutes. When the declaration asks for PKCE, the URL also carries a S256 challenge. A disconnected or error integration moves to `connecting` when connect starts. See [`backend/app/oauth.py`](../../backend/app/oauth.py) and [`backend/alembic/versions/0013_oauth_states.py`](../../backend/alembic/versions/0013_oauth_states.py).

`GET /api/oauth/callback` is the redirect address. It needs `manage`. A state that is changed, expired, already used, or from another user is refused with 400 `invalid_request`, and no token request is made. A valid callback exchanges the code, stores the access token, refresh token, and expiry in the vault, runs the connection test, and sends the browser to `/integrations/{id}` with `oauth=connected` or `oauth=error`. See [`backend/app/main.py`](../../backend/app/main.py).

Access and refresh tokens are encrypted like other vault values. Before a connector call, and when a connector asks `kit.oauth.access_token`, the core refreshes the access token if it expires within 5 minutes. A Postgres row lock on the integration makes sure only one refresh runs at a time. A temporary provider error is retried. Only `invalid_grant` sets the status to `disconnected`. Reconnecting uses the same integration id. After a provider 401, a connector can call `kit.oauth.refresh`. See [`backend/app/kit/oauth.py`](../../backend/app/kit/oauth.py) and [Secrets](secrets.md).

`POST /api/integrations/{id}/test` runs the same test again for a saved integration that is not a draft or connecting. The caller needs `manage` and reach to that integration. A passed test moves `error` back to `active`. A failed test moves `active` to `error`. See [`backend/app/integrations/routes.py`](../../backend/app/integrations/routes.py) and [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py).

If the connector's test raises, the API does not return the exception text, because that text can contain a token. It returns the error type instead. See [`backend/app/connectors/connection.py`](../../backend/app/connectors/connection.py).

A test result is written only if the integration's settings have not been saved again in the meantime. See `_test_and_store` in [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py).

The Vue app has no integrations screen. See [`frontend/src/router/index.ts`](../../frontend/src/router/index.ts).

Because this install ships no connector, a save against a real slug is refused until a connector is enabled.
