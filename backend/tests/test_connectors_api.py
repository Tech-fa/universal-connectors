from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_MASTER_KEY, admin_environ, reset_database, sign_in

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))


@pytest.fixture
def catalogue_client(postgres_database: str) -> Iterator[TestClient]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    os.environ["MASTER_KEYS"] = TEST_MASTER_KEY

    from app.connectors import registry
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["fakes.connectors.demo"]
    try:
        with TestClient(app) as client:
            sign_in(client)
            yield client
    finally:
        registry.CONNECTORS[:] = original
        registry.load_registry()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_catalogue(catalogue_client: TestClient) -> None:
    listing = catalogue_client.get("/api/connectors")
    assert listing.status_code == 200
    payload = listing.json()
    connectors = payload["items"]
    slugs = {item["slug"] for item in connectors}
    assert "demo" in slugs
    demo_item = next(item for item in connectors if item["slug"] == "demo")
    assert demo_item["form_schema"]
    assert demo_item["form_schema"]["properties"]
    assert demo_item["resources"] == ["message"]
    assert demo_item["oauth"] is False

    detail = catalogue_client.get("/api/connectors/demo")
    assert detail.status_code == 200
    body = detail.json()
    assert body["slug"] == "demo"
    assert body["form_schema"]
    assert body["form_schema"]["properties"]
    assert "x-ui" in body["form_schema"]["properties"]["account_name"]

    missing = catalogue_client.get("/api/connectors/does-not-exist")
    assert missing.status_code == 404
