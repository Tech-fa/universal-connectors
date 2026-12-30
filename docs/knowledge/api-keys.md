# API keys

A signed-in admin can create keys meant for agents and scripts. The keys screen is at `/keys`. See [`frontend/src/pages/ApiKeys.vue`](../../frontend/src/pages/ApiKeys.vue) and [`backend/app/api_keys/routes.py`](../../backend/app/api_keys/routes.py).

Each admin sees only their own keys. `GET /api/keys` pages like every [list](api-responses.md#lists); the keys screen reads all pages. See [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

API keys are created, listed, opened, rotated, and revoked only by a signed-in admin. An API key that calls those routes is refused with 403. See [`backend/app/api_keys/routes.py`](../../backend/app/api_keys/routes.py) and `needs_session` in [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py).

## Creating a key

The admin chooses a name, optional expiry, which integrations the key is for, and at least one of read, write, or manage. Read is selected by default. The page describes each permission in plain words.

Integrations may be `all`, a list of ids, or one connector slug. See `normalize_scopes` in [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

The full key looks like `ck_` plus a prefix and a secret. It is shown once, on create or rotate, in a window with Copy and a warning. That window closes only with **I have saved it**. While it is open, the rest of the page cannot create, revoke, or rotate another key. After it closes, or after a reload, the full key is gone from the page and from the keys store. After that only the prefix is stored in a readable form. The secret is stored as a SHA-256 hash. See [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py) and [`frontend/src/stores/apiKeys.ts`](../../frontend/src/stores/apiKeys.ts).

## Rotate and revoke

The page asks before revoke or rotate. Rotate asks how many days the old key keeps working. That choice is 0 to 7 days and starts at 1. Rotate makes a new key with the same name, scopes, and expiry. The old key can stay usable for 0 to 7 grace days. Zero revokes the old key at once. Rotating again can shorten a grace period; it cannot lengthen it. An expired or revoked key cannot be rotated. See `rotate_api_key` in [`backend/app/api_keys/service.py`](../../backend/app/api_keys/service.py).

Create and rotate return the full key once, so they refuse `Idempotency-Key` with 400 `invalid_request`. Revoke accepts the header. See [Idempotency-Key](idempotency.md).

Revoke marks the key revoked immediately.

## When the person who made a key is removed

All keys of the person are deleted with the account and are refused with 401 `invalid_api_key` at once. Make replacement keys first. See [Removing a person](access.md#removing-a-person). Changing or resetting a password does not touch keys.

## What a key can do today

A caller sends the key as `Authorization: Bearer` or as `X-API-Key`. The process checks the hash, then refuses a revoked or expired key. A successful call writes `last_used_at`. See [`backend/app/auth/api_keys.py`](../../backend/app/auth/api_keys.py) and [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py).

The scopes stored on the key are checked on each request. See [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py) and [Who may do what](access.md).

A key in a rotation grace period stays usable until `grace_until`. After that it is treated as revoked.
