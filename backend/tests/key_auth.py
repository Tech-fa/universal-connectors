"""Helpers shared by the API key authentication and scope tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg
from fastapi.testclient import TestClient

from conftest import TEST_MASTER_KEY, admin_environ, reset_database, sign_in

DEMO_SETTINGS = {"account_name": "acme", "api_token": "token-value", "region": "us"}


class KeyApi:
    """A signed-in admin, plus an anonymous client that authenticates only by key."""

    def __init__(self, admin: TestClient, anonymous: TestClient, database_url: str) -> None:
        self.admin = admin
        self.anonymous = anonymous
        self.database_url = database_url
        self.csrf = {"X-CSRF-Token": sign_in(admin)}

    def create_key(self, integrations: Any = "all", permissions: tuple[str, ...] = ("read",)) -> dict[str, Any]:
        response = self.admin.post(
            "/api/keys",
            json={
                "name": "bot",
                "scopes": {"integrations": integrations, "permissions": list(permissions)},
            },
            headers=self.csrf,
        )
        assert response.status_code == 201, response.text
        created: dict[str, Any] = response.json()
        return created

    def create_integration(self, slug: str) -> str:
        settings = DEMO_SETTINGS if slug == "demo" else {"title": "x"}
        response = self.admin.post(
            "/api/integrations",
            json={"connector_slug": slug, "settings": settings},
            headers=self.csrf,
        )
        assert response.status_code == 200, response.text
        integration_id: str = response.json()["id"]
        return integration_id

    def set_column(self, key_id: str, column: str, value: datetime) -> None:
        with psycopg.connect(self.database_url) as connection:
            connection.execute(f"UPDATE api_keys SET {column} = %s WHERE id = %s", (value, key_id))

    def last_used_at(self, key_id: str) -> datetime | None:
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                "SELECT last_used_at FROM api_keys WHERE id = %s", (key_id,)
            ).fetchone()
        assert row is not None
        value: datetime | None = row[0]
        return value


def bearer(key: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {key['key']}"}


@contextmanager
def running_key_api(database_url: str) -> Iterator[KeyApi]:
    reset_database(database_url)
    env = admin_environ()
    env["DATABASE_URL"] = database_url
    env["MASTER_KEYS"] = TEST_MASTER_KEY
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import registry
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["fakes.connectors.demo", "fakes.connectors.extra"]
    try:
        with TestClient(app) as admin:
            # Not entered as a context manager: the lifespan must run once.
            yield KeyApi(admin, TestClient(app), database_url)
    finally:
        registry.CONNECTORS[:] = original
        registry.load_registry()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
