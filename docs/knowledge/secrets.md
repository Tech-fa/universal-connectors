# Secrets

Secret form fields and named vault values, such as OAuth tokens stored later, are encrypted in Postgres. A stolen copy of the database is not enough to read them. See [`backend/app/vault.py`](../../backend/app/vault.py).

## Envelope encryption

Each integration has one random 32-byte data key. Secret values for that integration are encrypted with AES-256-GCM using that data key. The data key is encrypted with the first key in `MASTER_KEYS`. The wrapped data key is stored with a short fingerprint of the master key that wrapped it. The master key itself is never stored.

The integration id is bound as associated data on both the data key and each secret. Ciphertext copied onto another integration does not decrypt.

Plain text exists only in memory while a request or a connection test uses it.

## Where values live

Non-secret settings stay in `integrations.settings`. Secret form fields are removed from that JSON and stored in `integration_secrets`. The wrapped data key is stored in `integration_data_keys`. See [`backend/alembic/versions/0008_integration_secrets.py`](../../backend/alembic/versions/0008_integration_secrets.py).

When settings are saved, fields marked `secret: true` on the connector form are encrypted. The connection test and the connector handler receive those fields decrypted. See [`backend/app/integrations/store.py`](../../backend/app/integrations/store.py) and [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py).

A connector reads and writes named secrets for the current integration through `kit.vault`. See [`backend/app/kit/vault.py`](../../backend/app/kit/vault.py).

On upgrade, a migration encrypts secret fields that were already saved as plain JSON.

## Master keys

`MASTER_KEYS` holds one or more keys. The first key encrypts. Every listed key can decrypt. Decrypting a data key uses the stored fingerprint to pick the master key. If that fingerprint is not in `MASTER_KEYS`, the error names the missing fingerprint.

`connectors rotate-keys` re-wraps every data key with the first key in `MASTER_KEYS`. After it finishes, an old key can be removed. The command can be stopped and run again: a data key already wrapped with the first key is left as it is. See [`backend/app/cli.py`](../../backend/app/cli.py).
