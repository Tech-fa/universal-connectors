from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import admin_environ, reset_database

OAUTH_ONLY = {
    "client_id": "gmail-client-uc58",
    "client_secret": "gmail-client-secret-uc58",
}

EXPECTED_FIELDS = {
    "name",
    "client_id",
    "client_secret",
    "access",
    "labels",
    "backfill",
    "backfill_since",
    "backfill_count",
    "backfill_days",
    "poll_interval_minutes",
    "pubsub_project_id",
    "pubsub_topic",
    "pubsub_subscription",
    "pubsub_service_account",
}

EXPECTED_DEFAULTS: dict[str, Any] = {
    "access": "read_only",
    "labels": [],
    "backfill": "last_days",
    "backfill_days": 30,
    "poll_interval_minutes": 1,
}


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import registry
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.gmail"]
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


def _ui(schema: dict[str, Any], field_name: str) -> dict[str, Any]:
    field_schema = schema["properties"][field_name]
    hints: dict[str, Any] = field_schema["x-ui"]
    return hints


def test_fields(api: KeyApi) -> None:
    headers = bearer(api.create_key("all", ("read", "manage")))
    listing = api.anonymous.get("/api/connectors", headers=headers)
    assert listing.status_code == 200, listing.text
    slugs = {item["slug"] for item in listing.json()["items"]}
    assert "gmail" in slugs

    detail = api.anonymous.get("/api/connectors/gmail", headers=headers)
    assert detail.status_code == 200, detail.text
    schema = detail.json()["form_schema"]
    properties = schema["properties"]
    assert EXPECTED_FIELDS <= set(properties)

    redirect = schema["x-ui"]["redirect_url"]
    assert redirect.endswith("/api/oauth/callback")

    for field_name in EXPECTED_FIELDS:
        hints = _ui(schema, field_name)
        assert hints["label"]
        assert hints["help"]
        assert "Google Cloud Console" in hints["help"]
        assert hints["type"]

    assert _ui(schema, "client_id")["required"] is True
    assert _ui(schema, "client_secret")["required"] is True
    assert _ui(schema, "client_secret")["secret"] is True
    assert redirect in _ui(schema, "client_id")["help"] or "redirect" in _ui(schema, "client_id")["help"].lower()
    assert "redirect" in _ui(schema, "client_secret")["help"].lower()

    assert _ui(schema, "access")["type"] == "select"
    assert set(_ui(schema, "access")["options"]) == {"read_only", "read_write"}
    assert _ui(schema, "pubsub_service_account")["type"] == "json-file"
    assert _ui(schema, "pubsub_service_account")["secret"] is True
    assert _ui(schema, "pubsub_topic").get("pattern")

    for field_name, default in EXPECTED_DEFAULTS.items():
        assert _ui(schema, field_name)["default"] == default

    for field_name in EXPECTED_FIELDS - {"client_id", "client_secret"}:
        assert _ui(schema, field_name)["required"] is False

    created = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "gmail", "settings": OAUTH_ONLY},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["status"] == "connecting"
    assert body["settings"]["client_id"] == OAUTH_ONLY["client_id"]
    assert body["settings"]["client_secret"]["set"] is True
