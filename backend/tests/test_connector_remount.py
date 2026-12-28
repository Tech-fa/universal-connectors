from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from conftest import admin_environ, reset_database, sign_in


@pytest.fixture
def remount_env(postgres_database: str) -> Iterator[str]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import registry
    from app.settings import reset_settings_cache

    reset_settings_cache()
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["fakes.connectors.demo", "fakes.connectors.extra"]
    try:
        yield postgres_database
    finally:
        registry.CONNECTORS[:] = original
        registry.load_registry()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_repeated_remount_still_starts(remount_env: str) -> None:
    from app.connectors.mount import mount_connector_routers
    from app.connectors.registry import load_registry
    from app.main import app

    load_registry()
    for _ in range(400):
        mount_connector_routers(app)

    with TestClient(app) as client:
        sign_in(client)
        health = client.get("/api/health")
        assert health.status_code == 200, health.text
        listing = client.get("/api/connectors")
        assert listing.status_code == 200, listing.text
        slugs = {item["slug"] for item in listing.json()["items"]}
        assert slugs == {"demo", "extra"}
