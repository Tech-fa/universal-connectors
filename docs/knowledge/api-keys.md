# API keys

A signed-in admin can create keys meant for agents and scripts. The keys screen is at `/keys`. See [`frontend/src/views/ApiKeysView.vue`](../../frontend/src/views/ApiKeysView.vue) and [`backend/app/api_keys/routes.py`](../../backend/app/api_keys/routes.py).

Each admin sees only their own keys. See [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

## Creating a key

The admin chooses a name, optional expiry, which integrations the key is for, and at least one of read, write, or manage.

Integrations may be `all`, a list of ids, or one connector slug. See `normalize_scopes` in [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

The full key looks like `ck_` plus a prefix and a secret. It is shown once, on create or rotate. After that only the prefix is stored in a readable form. The secret is stored as a SHA-256 hash. See [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

## Rotate and revoke

Rotate makes a new key with the same name, scopes, and expiry. The old key can stay usable for 0 to 7 grace days. Zero revokes the old key at once. Rotating again can shorten a grace period; it cannot lengthen it. An expired or revoked key cannot be rotated. See `rotate_api_key` in [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

Revoke marks the key revoked immediately.

## What a key can do today

Nothing in the API accepts a key as proof of identity. Calls still need the signed-in session cookie. See [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py).

The scopes are stored and shown. They are not checked on any request.

`last_used_at` is stored and shown. Nothing updates it, so it stays empty. See [`backend/app/api_keys/models.py`](../../backend/app/api_keys/models.py) and [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).
