from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import admin_environ, reset_database

OAUTH_SETTINGS = {
    "client_id": "gmail-client-uc59",
    "client_secret": "gmail-client-secret-uc59",
}
EMAIL = "connect.user@gmail.com"
TOPIC = "projects/demo/topics/gmail-push"
SUBSCRIPTION = "gmail-push-sub"
SUBSCRIPTION_FULL = "projects/demo/subscriptions/gmail-push-sub"
PUSH_ACCOUNT = "gmail-api-push@system.gserviceaccount.com"


def _service_account() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    return json.dumps(
        {
            "type": "service_account",
            "client_email": "pubsub@demo.iam.gserviceaccount.com",
            "private_key": pem,
            "private_key_id": "uc59",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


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
    from app.connectors.gmail.client import configure_limiter, reset_limiter
    from app.jobs.worker import stop_worker
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    gmail.point_at(google.base_url)
    reset_limiter()
    configure_limiter(sleeper=lambda _seconds: None)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.gmail"]
    try:
        with TestClient(app) as admin:
            stop_worker()
            yield KeyApi(admin, TestClient(app), postgres_database)
    finally:
        reset_limiter()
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


def _create(api: KeyApi, headers: dict[str, str], settings: dict[str, Any] | None = None) -> dict[str, Any]:
    response = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "gmail", "name": "Gmail", "settings": settings or OAUTH_SETTINGS},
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


def _complete(api: KeyApi, headers: dict[str, str], integration_id: str) -> None:
    authorize_url = _connect_url(api, headers, integration_id)
    callback = _provider_redirect(authorize_url)
    finished = api.anonymous.get(callback, headers=headers, follow_redirects=False)
    assert finished.status_code == 200, finished.text
    assert "Connected" in finished.text


def _connected(api: KeyApi, google: Any) -> tuple[dict[str, str], str]:
    headers = _manage(api)
    google.email = EMAIL
    google.messages_total = 42
    created = _create(api, headers)
    _complete(api, headers, created["id"])
    return headers, created["id"]


def _patch_pubsub(api: KeyApi, headers: dict[str, str], integration_id: str, extra: dict[str, Any]) -> dict[str, Any]:
    response = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {**OAUTH_SETTINGS, **extra}},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _test(api: KeyApi, headers: dict[str, str], integration_id: str) -> dict[str, Any]:
    response = api.anonymous.post(f"/api/integrations/{integration_id}/test", headers=headers)
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _status(api: KeyApi, headers: dict[str, str], integration_id: str) -> str:
    response = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert response.status_code == 200, response.text
    status: str = response.json()["status"]
    return status


def _warnings(result: dict[str, Any]) -> list[dict[str, Any]]:
    raw = result.get("warnings")
    assert isinstance(raw, list) and raw
    for item in raw:
        assert item.get("hint")
        assert item.get("message")
    return raw


def _pubsub_settings(account: str) -> dict[str, Any]:
    return {
        "pubsub_project_id": "demo",
        "pubsub_topic": TOPIC,
        "pubsub_subscription": SUBSCRIPTION,
        "pubsub_service_account": account,
    }


def test_connection(api: KeyApi, google: Any) -> None:
    headers, integration_id = _connected(api, google)
    result = _test(api, headers, integration_id)
    assert result["ok"] is True
    address = result.get("email") or result.get("address")
    assert address == EMAIL
    assert result.get("messages_total") == 42
    assert _status(api, headers, integration_id) == "active"

    account = _service_account()

    google.topics = {}
    google.subscriptions = {SUBSCRIPTION_FULL: {"name": SUBSCRIPTION_FULL, "topic": TOPIC}}
    google.topic_iam = {}
    missing_topic = _patch_pubsub(api, headers, integration_id, _pubsub_settings(account))
    topic_result = missing_topic.get("test") or missing_topic.get("last_test") or _test(api, headers, integration_id)
    assert topic_result["ok"] is True
    topic_warnings = _warnings(topic_result)
    topic_hint = " ".join(item["hint"] for item in topic_warnings if item.get("field") == "pubsub_topic")
    assert topic_hint
    assert "topic" in topic_hint.lower()
    assert _status(api, headers, integration_id) == "active"

    google.topics = {TOPIC: {"name": TOPIC}}
    google.subscriptions = {}
    google.topic_iam = {
        TOPIC: [{"role": "roles/pubsub.publisher", "members": [f"serviceAccount:{PUSH_ACCOUNT}"]}]
    }
    missing_sub = _patch_pubsub(api, headers, integration_id, _pubsub_settings(account))
    sub_result = missing_sub.get("test") or missing_sub.get("last_test") or _test(api, headers, integration_id)
    assert sub_result["ok"] is True
    sub_warnings = _warnings(sub_result)
    sub_hint = " ".join(item["hint"] for item in sub_warnings if item.get("field") == "pubsub_subscription")
    assert sub_hint
    assert "subscription" in sub_hint.lower()
    assert _status(api, headers, integration_id) == "active"

    google.topics = {TOPIC: {"name": TOPIC}}
    google.subscriptions = {SUBSCRIPTION_FULL: {"name": SUBSCRIPTION_FULL, "topic": TOPIC}}
    google.topic_iam = {TOPIC: []}
    missing_perm = _patch_pubsub(api, headers, integration_id, _pubsub_settings(account))
    perm_result = missing_perm.get("test") or missing_perm.get("last_test") or _test(api, headers, integration_id)
    assert perm_result["ok"] is True
    perm_warnings = _warnings(perm_result)
    perm_hint = " ".join(item["hint"] for item in perm_warnings)
    assert PUSH_ACCOUNT in perm_hint
    assert _status(api, headers, integration_id) == "active"

    hints = {topic_hint, sub_hint, perm_hint}
    assert len(hints) == 3


def test_direct_connection_uses_client(api: KeyApi, google: Any) -> None:
    headers, integration_id = _connected(api, google)
    from app.connectors.gmail.connection_test import test_connection
    from app.kit.context import set_vault_integration

    set_vault_integration(UUID(integration_id))
    try:
        result = test_connection(OAUTH_SETTINGS)
    finally:
        set_vault_integration(None)
    assert result["ok"] is True
    assert result["email"] == EMAIL
    assert result["messages_total"] == 42
    assert headers
