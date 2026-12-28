from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import admin_environ, reset_database

OAUTH_SETTINGS = {
    "client_id": "gmail-client-uc58",
    "client_secret": "gmail-client-secret-uc58",
}
FIRST_EMAIL = "first.user@gmail.com"
SECOND_EMAIL = "second.user@gmail.com"
READ_SCOPES = {"gmail.readonly"}
WRITE_SCOPES = {"gmail.modify", "gmail.send"}


@pytest.fixture
def google() -> Iterator[Any]:
    from fakes.google import FakeGoogle

    running = FakeGoogle().start()
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def api(postgres_database: str, google: Any) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import gmail, registry
    from app.jobs.worker import stop_worker
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    gmail.point_at(google.base_url)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.gmail"]
    try:
        with TestClient(app) as admin:
            stop_worker()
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


def _create(api: KeyApi, headers: dict[str, str], settings: dict[str, Any]) -> dict[str, Any]:
    response = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "gmail", "name": "Gmail", "settings": settings},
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


def _finish(client: TestClient, callback_path: str, headers: dict[str, str]) -> httpx.Response:
    response: httpx.Response = client.get(callback_path, headers=headers, follow_redirects=False)
    return response


def _complete(api: KeyApi, headers: dict[str, str], integration_id: str) -> tuple[str, httpx.Response]:
    authorize_url = _connect_url(api, headers, integration_id)
    callback = _provider_redirect(authorize_url)
    finished = _finish(api.anonymous, callback, headers)
    return authorize_url, finished


def _requested_scopes(authorize_url: str) -> set[str]:
    query = parse_qs(urlparse(authorize_url).query)
    raw = query.get("scope", [""])[0]
    return {item for item in raw.split() if item}


def _saved_email(api: KeyApi, headers: dict[str, str], integration_id: str) -> str:
    response = api.anonymous.get(
        f"/gmail-integration/{integration_id}/account",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    email: str = response.json()["email"]
    return email


@pytest.mark.parametrize(
    ("access", "expected"),
    [
        ("read_only", READ_SCOPES),
        ("read_write", WRITE_SCOPES),
    ],
)
def test_connect(api: KeyApi, google: Any, access: str, expected: set[str]) -> None:
    headers = _manage(api)
    google.email = FIRST_EMAIL
    created = _create(api, headers, {**OAUTH_SETTINGS, "access": access})
    assert created["status"] == "connecting"

    authorize_url, finished = _complete(api, headers, created["id"])
    query = parse_qs(urlparse(authorize_url).query)
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert _requested_scopes(authorize_url) == expected

    assert finished.status_code == 200, finished.text
    assert "Connected" in finished.text

    read = api.anonymous.get(f"/api/integrations/{created['id']}", headers=headers)
    assert read.status_code == 200, read.text
    assert read.json()["status"] == "active"
    assert _saved_email(api, headers, created["id"]) == FIRST_EMAIL


def test_other_account(api: KeyApi, google: Any) -> None:
    headers = _manage(api)
    google.email = FIRST_EMAIL
    created = _create(api, headers, {**OAUTH_SETTINGS, "access": "read_only"})
    _authorize, finished = _complete(api, headers, created["id"])
    assert finished.status_code == 200, finished.text
    assert "Connected" in finished.text
    assert _saved_email(api, headers, created["id"]) == FIRST_EMAIL

    google.email = SECOND_EMAIL
    _authorize_again, refused = _complete(api, headers, created["id"])
    assert refused.status_code == 200, refused.text
    assert "Could not connect" in refused.text

    read = api.anonymous.get(f"/api/integrations/{created['id']}", headers=headers)
    assert read.status_code == 200, read.text
    body = read.json()
    assert body["status"] == "error"
    last_error = str(body.get("last_error") or "")
    assert FIRST_EMAIL in last_error
    assert SECOND_EMAIL in last_error
    named = " ".join(
        [
            last_error,
            str(body.get("last_test") or ""),
        ]
    )
    assert FIRST_EMAIL in named
    assert SECOND_EMAIL in named
    assert _saved_email_after_error(api, headers, created["id"]) == FIRST_EMAIL

    google.email = FIRST_EMAIL
    retest = api.anonymous.post(f"/api/integrations/{created['id']}/test", headers=headers)
    assert retest.status_code == 200, retest.text
    assert retest.json()["ok"] is True
    restored = api.anonymous.get(f"/api/integrations/{created['id']}", headers=headers)
    assert restored.json()["status"] == "active"
    assert _saved_email(api, headers, created["id"]) == FIRST_EMAIL


def _saved_email_after_error(api: KeyApi, headers: dict[str, str], integration_id: str) -> str:
    from uuid import UUID

    from app.kit.context import set_vault_integration
    from app.vault import decrypt_secret

    set_vault_integration(UUID(integration_id))
    try:
        email = decrypt_secret(UUID(integration_id), "connected_email")
    finally:
        set_vault_integration(None)
    assert isinstance(email, str)
    return email


def test_missing_scope_goes_to_error(api: KeyApi, google: Any) -> None:
    headers = _manage(api)
    google.email = FIRST_EMAIL
    google.granted_scopes = "gmail.modify"
    created = _create(api, headers, {**OAUTH_SETTINGS, "access": "read_write"})
    _authorize, finished = _complete(api, headers, created["id"])
    assert finished.status_code == 200, finished.text
    assert "Could not connect" in finished.text
    read = api.anonymous.get(f"/api/integrations/{created['id']}", headers=headers)
    body = read.json()
    assert body["status"] == "error"
    assert "gmail.send" in str(body.get("last_error") or "")
    named = f"{body.get('last_error') or ''} {body.get('last_test') or ''}"
    assert "gmail.send" in named
