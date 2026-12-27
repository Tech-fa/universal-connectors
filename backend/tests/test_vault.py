from __future__ import annotations

import base64
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api

from conftest import CONNECTORS_BIN, TEST_MASTER_KEY, reset_database, settings_environ

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

BACKEND_DIR = Path(__file__).resolve().parents[1]
PLAIN_SECRET = "vault-plain-secret-uc44-do-not-store"
KEY_A = TEST_MASTER_KEY
KEY_B = base64.standard_b64encode(bytes(range(32, 64))).decode("ascii")


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        from fakes.connectors import demo

        demo.ping_calls.clear()
        yield running
        demo.ping_calls.clear()


def _secret_settings(secret: str = PLAIN_SECRET) -> dict[str, Any]:
    return {**DEMO_SETTINGS, "api_token": secret}


def _save_secret(api: KeyApi, secret: str = PLAIN_SECRET) -> str:
    response = api.admin.post(
        "/api/integrations",
        json={"connector_slug": "demo", "settings": _secret_settings(secret)},
        headers=api.csrf,
    )
    assert response.status_code == 200, response.text
    integration_id: str = response.json()["id"]
    return integration_id


def _table_dump(database_url: str) -> str:
    chunks: list[str] = []
    with psycopg.connect(database_url) as connection:
        tables = connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
        for (table,) in tables:
            rows = connection.execute(f'SELECT * FROM "{table}"').fetchall()
            chunks.append(table)
            for row in rows:
                for value in row:
                    chunks.append(_cell_text(value))
    return "\n".join(chunks)


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace") + value.hex()
    return str(value)


def _plain_matches(database_url: str, secret: str) -> int:
    dump = _table_dump(database_url)
    return dump.count(secret)


def test_encrypted_at_rest(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id = _save_secret(api)
    matches = _plain_matches(api.database_url, PLAIN_SECRET)
    assert matches == 0, f"plain secret appeared {matches} times in the database"

    key = api.create_key("all", ("read",))
    response = api.anonymous.get(
        f"/demo-integration/{integration_id}/ping",
        headers=bearer(key),
    )
    assert response.status_code == 200, response.text
    assert len(demo.ping_calls) == 1
    assert demo.ping_calls[0]["settings"]["api_token"] == PLAIN_SECRET
    assert demo.ping_calls[0]["settings"]["account_name"] == "acme"


def test_bound_to_integration(api: KeyApi) -> None:
    from app.vault import VaultError, decrypt_integration_settings

    source_id = _save_secret(api, "source-secret-uc44")
    target_id = _save_secret(api, "target-secret-uc44")

    with psycopg.connect(api.database_url) as connection:
        source_key = connection.execute(
            "SELECT wrapped_key, master_key_fingerprint FROM integration_data_keys WHERE integration_id = %s",
            (source_id,),
        ).fetchone()
        source_secrets = connection.execute(
            "SELECT name, ciphertext FROM integration_secrets WHERE integration_id = %s",
            (source_id,),
        ).fetchall()
        assert source_key is not None
        assert source_secrets
        connection.execute(
            """
            UPDATE integration_data_keys
            SET wrapped_key = %s, master_key_fingerprint = %s
            WHERE integration_id = %s
            """,
            (source_key[0], source_key[1], target_id),
        )
        connection.execute(
            "DELETE FROM integration_secrets WHERE integration_id = %s",
            (target_id,),
        )
        for name, ciphertext in source_secrets:
            connection.execute(
                """
                INSERT INTO integration_secrets (integration_id, name, ciphertext)
                VALUES (%s, %s, %s)
                """,
                (target_id, name, ciphertext),
            )
        connection.commit()
        stored = connection.execute(
            "SELECT settings FROM integrations WHERE id = %s",
            (target_id,),
        ).fetchone()
        assert stored is not None

    with pytest.raises(VaultError):
        decrypt_integration_settings(uuid.UUID(target_id), stored[0])


def test_rotation(api: KeyApi) -> None:
    from app.settings import reset_settings_cache
    from app.vault import decrypt_secret

    first_id = _save_secret(api, "rotate-secret-one-uc44")
    second_id = _save_secret(api, "rotate-secret-two-uc44")

    env = settings_environ()
    env["DATABASE_URL"] = api.database_url
    env["MASTER_KEYS"] = f"{KEY_B},{KEY_A}"
    result = subprocess.run(
        [str(CONNECTORS_BIN), "rotate-keys"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    previous = os.environ.get("MASTER_KEYS")
    os.environ["MASTER_KEYS"] = KEY_B
    reset_settings_cache()
    try:
        decrypted = [
            decrypt_secret(uuid.UUID(first_id), "api_token"),
            decrypt_secret(uuid.UUID(second_id), "api_token"),
        ]
    finally:
        if previous is None:
            os.environ.pop("MASTER_KEYS", None)
        else:
            os.environ["MASTER_KEYS"] = previous
        reset_settings_cache()

    assert decrypted == ["rotate-secret-one-uc44", "rotate-secret-two-uc44"]


def test_missing_master_key_names_fingerprint(api: KeyApi) -> None:
    from app.settings import reset_settings_cache
    from app.vault import VaultError, decrypt_secret, master_key_fingerprint

    integration_id = _save_secret(api)
    fingerprint = master_key_fingerprint(base64.standard_b64decode(KEY_A))

    previous = os.environ.get("MASTER_KEYS")
    os.environ["MASTER_KEYS"] = KEY_B
    reset_settings_cache()
    try:
        with pytest.raises(VaultError) as raised:
            decrypt_secret(uuid.UUID(integration_id), "api_token")
    finally:
        if previous is None:
            os.environ.pop("MASTER_KEYS", None)
        else:
            os.environ["MASTER_KEYS"] = previous
        reset_settings_cache()

    assert fingerprint in str(raised.value)


def test_kit_vault_round_trip(api: KeyApi) -> None:
    from app.kit import vault
    from app.kit.context import set_vault_integration

    integration_id = uuid.UUID(_save_secret(api))
    set_vault_integration(integration_id)
    try:
        vault.set("oauth_access_token", "oauth-token-uc44")
        assert vault.get("oauth_access_token") == "oauth-token-uc44"
        vault.delete("oauth_access_token")
        with pytest.raises(vault.VaultError):
            vault.get("oauth_access_token")
    finally:
        set_vault_integration(None)

    matches = _plain_matches(api.database_url, "oauth-token-uc44")
    assert matches == 0


@pytest.mark.parametrize(
    ("path", "token"),
    [("vault", "handler-token"), ("vault-async", "async-handler-token")],
)
def test_handler_uses_kit_vault(api: KeyApi, path: str, token: str) -> None:
    integration_id = _save_secret(api)
    key = api.create_key("all", ("read",))
    response = api.anonymous.get(
        f"/demo-integration/{integration_id}/{path}", headers=bearer(key)
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"token": token}
    assert _plain_matches(api.database_url, token) == 0


def test_vault_values_stay_out_of_settings(api: KeyApi) -> None:
    """The extra connector has no secret field, so its settings gain nothing."""

    from app.vault import decrypt_integration_settings, encrypt_secret

    integration_id = uuid.UUID(api.create_integration("extra"))
    encrypt_secret(integration_id, "oauth_access_token", "oauth-token-uc44")
    settings = decrypt_integration_settings(integration_id, {"title": "x"}, "extra")
    assert settings == {"title": "x"}


@pytest.mark.parametrize("value", [1234, True, {"key": "v"}, "", "nul\x00", '"quoted"', "é"])
def test_secret_value_keeps_its_type(api: KeyApi, value: Any) -> None:
    from app.vault import decrypt_integration_settings, encrypt_secret

    integration_id = uuid.UUID(_save_secret(api))
    encrypt_secret(integration_id, "api_token", value)
    settings = decrypt_integration_settings(integration_id, {}, "demo")
    assert settings["api_token"] == value
    assert type(settings["api_token"]) is type(value)


def test_concurrent_first_secrets_all_stored(api: KeyApi) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.vault import decrypt_secret, encrypt_secret

    workers = 4
    for _ in range(5):
        integration_id = uuid.UUID(api.create_integration("extra"))
        barrier = Barrier(workers)

        def store(index: int) -> None:
            barrier.wait(timeout=10)
            encrypt_secret(integration_id, f"token_{index}", f"value-{index}")
            encrypt_secret(integration_id, "shared", "same")

        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(store, range(workers)))
        for index in range(workers):
            assert decrypt_secret(integration_id, f"token_{index}") == f"value-{index}"
        assert decrypt_secret(integration_id, "shared") == "same"


def test_migration_encrypts_existing_plaintext(postgres_database: str) -> None:
    reset_database(postgres_database)
    env = settings_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import registry
    from app.db import alembic_config, configure_engine, dispose_engine, upgrade_to_head
    from app.settings import reset_settings_cache
    from app.vault import decrypt_secret

    reset_settings_cache()
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["fakes.connectors.demo"]
    integration_id = uuid.uuid4()
    try:
        configure_engine(postgres_database)
        config = alembic_config(postgres_database)
        command.upgrade(config, "0007_integration_status")
        with psycopg.connect(postgres_database) as connection:
            connection.execute(
                """
                INSERT INTO integrations (
                    id, connector_slug, settings, last_test, status, created_at, updated_at
                )
                VALUES (%s, 'demo', %s::jsonb, NULL, 'active', NOW(), NOW())
                """,
                (
                    integration_id,
                    '{"account_name":"acme","api_token":"%s","region":"us"}' % PLAIN_SECRET,
                ),
            )
            connection.commit()
        upgrade_to_head()
        matches = _plain_matches(postgres_database, PLAIN_SECRET)
        assert matches == 0, f"plain secret appeared {matches} times after migration"
        assert decrypt_secret(integration_id, "api_token") == PLAIN_SECRET
    finally:
        registry.CONNECTORS[:] = original
        registry.load_registry()
        dispose_engine()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_connection_test_receives_decrypted_secret(api: KeyApi) -> None:
    from app.connectors.registry import get_enabled

    loaded = get_enabled("demo")
    assert loaded is not None
    seen: list[dict[str, Any]] = []
    original = loaded.connection_test

    def wrapped(settings: dict[str, Any]) -> Any:
        seen.append(dict(settings))
        return original(settings)

    loaded.connection_test = wrapped
    integration_id = _save_secret(api)
    response = api.admin.post(
        f"/api/integrations/{integration_id}/test",
        headers=api.csrf,
    )
    assert response.status_code == 200, response.text
    assert seen
    assert seen[-1]["api_token"] == PLAIN_SECRET
