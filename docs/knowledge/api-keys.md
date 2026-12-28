# API keys

A signed-in admin can create keys meant for agents and scripts. The keys screen is at `/keys`. See [`frontend/src/pages/ApiKeysPage.vue`](../../frontend/src/pages/ApiKeysPage.vue) and [`backend/app/api_keys/routes.py`](../../backend/app/api_keys/routes.py).

Each admin sees only their own keys. `GET /api/keys` pages like every [list](api-responses.md#lists); the keys screen reads all pages. See [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

An API key with `read` and `integrations: all` can list and open that admin's keys. A key with `manage` and `integrations: all` can also create, rotate, and revoke them, but it cannot grant a permission it does not have. See [`backend/app/api_keys/routes.py`](../../backend/app/api_keys/routes.py) and [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py).

## Creating a key

The admin chooses a name, optional expiry, which integrations the key is for, and at least one of read, write, or manage.

Integrations may be `all`, a list of ids, or one connector slug. See `normalize_scopes` in [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

The full key looks like `ck_` plus a prefix and a secret. It is shown once, on create or rotate. After that only the prefix is stored in a readable form. The secret is stored as a SHA-256 hash. See [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

## Rotate and revoke

Rotate makes a new key with the same name, scopes, and expiry. The old key can stay usable for 0 to 7 grace days. Zero revokes the old key at once. Rotating again can shorten a grace period; it cannot lengthen it. An expired or revoked key cannot be rotated. See `rotate_api_key` in [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

Create and rotate return the full key once, so they refuse `Idempotency-Key` with 400 `invalid_request`. Revoke accepts the header. See [Idempotency-Key](idempotency.md).

Revoke marks the key revoked immediately.

## What a key can do today

A caller sends the key as `Authorization: Bearer` or as `X-API-Key`. The process checks the hash, then refuses a revoked or expired key. A successful call writes `last_used_at`. See [`backend/app/auth/api_keys.py`](../../backend/app/auth/api_keys.py) and [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py).

The scopes stored on the key are checked on each request. See [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py) and [Who may do what](access.md).

A key in a rotation grace period stays usable until `grace_until`. After that it is treated as revoked.
