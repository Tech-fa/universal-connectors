from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import TEST_ADMIN_PASSWORD, admin_environ, reset_database

OAUTH_SETTINGS = {"client_id": "oauth-client-uc51", "client_secret": "oauth-client-secret-uc51"}
OTHER_EMAIL = "other-admin@example.com"


@pytest.fixture
def provider() -> Iterator[Any]:
    from fakes.oauth_provider import FakeOAuthProvider

    running = FakeOAuthProvider().start()
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def api(postgres_database: str, provider: Any) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from fakes.connectors import oauthdemo

    from app.connectors import registry
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    oauthdemo.point_at(provider.authorize_url, provider.token_url, provider.revoke_url)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["fakes.connectors.oauthdemo"]
    try:
        with TestClient(app) as admin:
            yield KeyApi(admin, TestClient(app), postgres_database)
    finally:
        registry.CONNECTORS[:] = original
        registry.load_registry()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _manage(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read", "manage", "write")))


def _create(api: KeyApi, headers: dict[str, str]) -> dict[str, Any]:
    response = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "oauthdemo", "name": "OAuth", "settings": OAUTH_SETTINGS},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _connect_url(api: KeyApi, headers: dict[str, str], integration_id: str) -> str:
    started = api.anonymous.post(f"/api/integrations/{integration_id}/connect", headers=headers)
    assert started.status_code == 200, started.text
    url: str = started.json()["authorization_url"]
    return url


def _provider_redirect(authorize_url: str) -> str:
    jumped = httpx.get(authorize_url, follow_redirects=False, timeout=5.0)
    assert jumped.status_code == 302, jumped.text
    location = jumped.headers["location"]
    parsed = urlparse(location)
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


def _finish(client: TestClient, callback_path: str, headers: dict[str, str] | None = None) -> httpx.Response:
    response: httpx.Response = client.get(callback_path, headers=headers or {}, follow_redirects=False)
    return response


def _complete(api: KeyApi, headers: dict[str, str], integration_id: str) -> httpx.Response:
    callback = _provider_redirect(_connect_url(api, headers, integration_id))
    finished = _finish(api.anonymous, callback, headers)
    return finished


def _plain_matches(database_url: str, secret: str) -> int:
    chunks: list[str] = []
    with psycopg.connect(database_url) as connection:
        tables = connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
        for (table,) in tables:
            rows = connection.execute(f'SELECT * FROM "{table}"').fetchall()
            for row in rows:
                for value in row:
                    chunks.append(_cell_text(value))
    return "\n".join(chunks).count(secret)


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace") + value.hex()
    return str(value)


def _insert_other_user(database_url: str) -> None:
    from app.auth.passwords import hash_password

    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO users (id, email, password_hash, is_admin, created_at)
            VALUES (%s, %s, %s, true, %s)
            """,
            (uuid.uuid4(), OTHER_EMAIL, hash_password(TEST_ADMIN_PASSWORD), datetime.now(timezone.utc)),
        )
        connection.commit()


def test_connect(api: KeyApi, provider: Any) -> None:
    headers = _manage(api)
    created = _create(api, headers)
    assert created["status"] == "connecting"
    schema = api.anonymous.get("/api/connectors/oauthdemo", headers=headers)
    assert schema.status_code == 200, schema.text
    redirect = schema.json()["form_schema"]["x-ui"]["redirect_url"]
    assert redirect.endswith("/api/oauth/callback")

    finished = _complete(api, headers, created["id"])
    assert finished.status_code == 302, finished.text
    assert finished.headers["location"].startswith(f"/integrations/{created['id']}")
    assert "oauth=connected" in finished.headers["location"]

    read = api.anonymous.get(f"/api/integrations/{created['id']}", headers=headers)
    assert read.status_code == 200, read.text
    assert read.json()["status"] == "active"
    assert _plain_matches(api.database_url, provider.access_token) == 0
    assert _plain_matches(api.database_url, provider.refresh_token) == 0
    ping = api.anonymous.get(
        f"/oauthdemo-integration/{created['id']}/ping",
        headers=headers,
    )
    assert ping.status_code == 200, ping.text


def test_state(api: KeyApi, provider: Any) -> None:
    headers = _manage(api)
    created = _create(api, headers)
    callback = _provider_redirect(_connect_url(api, headers, created["id"]))
    parsed = urlparse(callback)
    query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    token_calls_before = provider.token_calls

    changed = dict(query)
    changed["state"] = query["state"][:-1] + ("0" if query["state"][-1] != "0" else "1")
    refused_changed = _finish(
        api.anonymous,
        parsed.path + "?" + "&".join(f"{key}={value}" for key, value in changed.items()),
        headers,
    )

    expired_callback = _provider_redirect(_connect_url(api, headers, created["id"]))
    expired_query = {key: values[0] for key, values in parse_qs(urlparse(expired_callback).query).items()}
    nonce = expired_query["state"].split(".", 1)[0]
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE oauth_states SET expires_at = %s WHERE nonce = %s",
            (datetime.now(timezone.utc) - timedelta(minutes=1), nonce),
        )
        connection.commit()
    refused_expired = _finish(api.anonymous, expired_callback, headers)

    used_callback = _provider_redirect(_connect_url(api, headers, created["id"]))
    first_use = _finish(api.anonymous, used_callback, headers)
    assert first_use.status_code == 302, first_use.text
    token_calls_after_use = provider.token_calls
    refused_used = _finish(api.anonymous, used_callback, headers)

    other_created = _create(api, headers)
    other_callback = _provider_redirect(_connect_url(api, headers, other_created["id"]))
    _insert_other_user(api.database_url)
    other = TestClient(api.admin.app)
    signed = other.post(
        "/api/auth/sign-in",
        json={"email": OTHER_EMAIL, "password": TEST_ADMIN_PASSWORD},
    )
    assert signed.status_code == 200, signed.text
    refused_other = other.get(other_callback, follow_redirects=False)

    refused = (refused_changed, refused_expired, refused_used, refused_other)
    assert all(response.status_code >= 400 for response in refused)
    assert provider.token_calls == token_calls_after_use
    assert token_calls_after_use == token_calls_before + 1


def test_single_refresh(api: KeyApi, provider: Any) -> None:
    headers = _manage(api)
    created = _create(api, headers)
    finished = _complete(api, headers, created["id"])
    assert finished.status_code == 302, finished.text
    token_calls_after_connect = provider.token_calls

    from app.vault import encrypt_secret

    soon = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    encrypt_secret(uuid.UUID(created["id"]), "oauth_expires_at", soon)

    def ping() -> int:
        response = api.anonymous.get(
            f"/oauthdemo-integration/{created['id']}/ping",
            headers=headers,
        )
        status: int = response.status_code
        return status

    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(lambda _: ping(), range(10)))

    assert statuses == [200] * 10
    refresh_calls = provider.token_calls - token_calls_after_connect
    assert refresh_calls == 1


def test_reconnect(api: KeyApi, provider: Any) -> None:
    headers = _manage(api)
    created = _create(api, headers)
    finished = _complete(api, headers, created["id"])
    assert finished.status_code == 302, finished.text
    integration_id = created["id"]

    provider.reject_refresh = True
    from app.vault import encrypt_secret

    expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    encrypt_secret(uuid.UUID(integration_id), "oauth_expires_at", expired)
    refused = api.anonymous.get(
        f"/oauthdemo-integration/{integration_id}/ping",
        headers=headers,
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "integration_disconnected"
    read = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert read.json()["status"] == "disconnected"

    provider.reject_refresh = False
    again = _complete(api, headers, integration_id)
    assert again.status_code == 302, again.text
    restored = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert restored.status_code == 200, restored.text
    assert restored.json()["id"] == integration_id
    assert restored.json()["status"] == "active"


def test_force_refresh_once(api: KeyApi, provider: Any) -> None:
    headers = _manage(api)
    created = _create(api, headers)
    finished = _complete(api, headers, created["id"])
    assert finished.status_code == 302, finished.text
    token_calls_after_connect = provider.token_calls

    from app.kit.context import set_vault_integration
    from app.oauth import access_token

    def force() -> str:
        set_vault_integration(uuid.UUID(created["id"]))
        return access_token(uuid.UUID(created["id"]), force_refresh=True)

    with ThreadPoolExecutor(max_workers=10) as pool:
        tokens = list(pool.map(lambda _: force(), range(10)))

    assert all(tokens)
    assert provider.token_calls - token_calls_after_connect == 1


def test_callback_provider_refusal_redirects(api: KeyApi, provider: Any) -> None:
    headers = _manage(api)
    created = _create(api, headers)
    callback = _provider_redirect(_connect_url(api, headers, created["id"]))
    parsed = urlparse(callback)
    query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    query["code"] = "not-a-real-code"
    refused = _finish(
        api.anonymous,
        parsed.path + "?" + "&".join(f"{key}={value}" for key, value in query.items()),
        headers,
    )
    assert refused.status_code == 302, refused.text
    assert refused.headers["location"].startswith(f"/integrations/{created['id']}")
    assert "oauth=error" in refused.headers["location"]
    read = api.anonymous.get(f"/api/integrations/{created['id']}", headers=headers)
    assert read.json()["status"] == "connecting"


def test_paused_callback_keeps_paused(api: KeyApi, provider: Any) -> None:
    headers = _manage(api)
    created = _create(api, headers)
    finished = _complete(api, headers, created["id"])
    assert finished.status_code == 302, finished.text

    callback = _provider_redirect(_connect_url(api, headers, created["id"]))
    paused = api.anonymous.post(f"/api/integrations/{created['id']}/pause", headers=headers)
    assert paused.status_code == 200, paused.text
    leftover = _finish(api.anonymous, callback, headers)
    assert leftover.status_code == 302, leftover.text
    assert "oauth=error" in leftover.headers["location"]
    read = api.anonymous.get(f"/api/integrations/{created['id']}", headers=headers)
    assert read.json()["status"] == "paused"
