# Secrets

Secret form fields and named vault values, including OAuth access tokens, refresh tokens, and expiry times, are encrypted in Postgres. A stolen copy of the database is not enough to read them. See [`backend/app/vault.py`](../../backend/app/vault.py) and [Integrations](integrations.md).

## Envelope encryption

Each integration has one random 32-byte data key. Secret values for that integration are encrypted with AES-256-GCM using that data key. The data key is encrypted with the first key in `MASTER_KEYS`. The wrapped data key is stored with a short fingerprint of the master key that wrapped it. The master key itself is never stored. Deleting the integration deletes its secrets and its data key. See [Integrations](integrations.md).

The integration id is bound as associated data on both the data key and each secret. Ciphertext copied onto another integration does not decrypt.

Plain text exists only in memory while a request or a connection test uses it. A value decrypted during a request or a job is added to the log filter until that request or job ends, and the same values are removed from error bodies and job errors. See [Logs](logs.md).

## Secrets of the install

The webhook address for [alerts](alerts.md) belongs to no integration. It is stored in `install_secrets`, encrypted in the same way with a data key of its own, and its name is bound as associated data. `connectors rotate-keys` covers it.

The address and the signing secret of a [webhook](webhooks.md) belong to its integration. They are stored in `integration_secrets` with the integration's data key.

## Where values live

Non-secret settings stay in `integrations.settings`. Secret form fields are removed from that JSON and stored in `integration_secrets`. The wrapped data key is stored in `integration_data_keys`. See [`backend/alembic/versions/0008_integration_secrets.py`](../../backend/alembic/versions/0008_integration_secrets.py).

When settings are saved, fields marked `secret: true` on the connector form are encrypted. The connection test and the connector handler receive those fields decrypted. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py) and [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py).

Management API answers never include a secret value. Each secret field is `{ "set": true }` or `{ "set": false }`. A string secret of 12 characters or more also shows `last4`. A file secret shows only whether it is set. If a stored secret cannot be decrypted, the field is still `{ "set": true }` and `last4` is left out, so listing integrations does not fail. On change, an omitted or empty secret keeps its stored value, sending back that `{set, last4}` object also keeps it, a new value replaces it, and `null` clears an optional secret. See [Integrations](integrations.md).

A connector reads and writes named secrets for the current integration through `kit.vault`. See [`backend/app/kit/vault.py`](../../backend/app/kit/vault.py).

This works inside a connector route handler. Reading a name that is not stored raises `vault.VaultError`. Named values are not added to the settings the handler receives.

On upgrade, a migration encrypts secret fields that were already saved as plain JSON. If an integration's connector is not enabled at that moment, its secret fields are unknown, so its settings are left as they are and a warning names the integration.

A secret keeps its JSON type: a number saved in a secret field comes back as a number.

## Master keys

`MASTER_KEYS` holds one or more keys. The first key encrypts. Every listed key can decrypt. Decrypting a data key uses the stored fingerprint to pick the master key. If that fingerprint is not in `MASTER_KEYS`, the error names the missing fingerprint.

`connectors rotate-keys` re-wraps every data key with the first key in `MASTER_KEYS`. It prints how many data keys it changed. The command can be stopped and run again: a data key already wrapped with the first key is left as it is. See [`backend/app/cli.py`](../../backend/app/cli.py).

To replace a key, put the new key first in `MASTER_KEYS` and keep the old one after it. Restart the server, run `connectors rotate-keys`, then remove the old key and restart again. The first restart matters, because a server still running with the old order wraps new data keys with the old key.

Losing every master key makes stored credentials unrecoverable. A database dump without `MASTER_KEYS` cannot decrypt integration secrets. Back up the dump and the keys together, and restore both. The commands are in [`README.md`](../../README.md). See [Deployment](deployment.md).
