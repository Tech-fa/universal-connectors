from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi

from conftest import admin_environ, reset_database
from quickbooks.helpers import NOW, Account, invoice, set_now


@pytest.fixture
def intuit() -> Iterator[Any]:
    """A company with one customer and one open invoice."""

    from fakes.quickbooks import FakeIntuit

    running = FakeIntuit().start()
    running.put("Customer", "1", DisplayName="Red Rock Diner", Balance=100.0)
    running.put("Invoice", "130", **invoice("1037"))
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def waits() -> list[float]:
    """How long the client would have waited between tries."""

    return []


@pytest.fixture
def api(postgres_database: str, intuit: Any, waits: list[float]) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = {**admin_environ(), "DATABASE_URL": postgres_database, "ALLOW_PRIVATE_WEBHOOKS": "true"}
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import quickbooks, registry
    from app.connectors.quickbooks.client import set_sleeper
    from app.jobs.worker import stop_worker
    from app.kit import runtime
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    quickbooks.point_at(intuit.base_url)
    set_sleeper(waits.append)
    set_now(intuit, NOW)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.quickbooks"]
    try:
        with TestClient(app) as admin:
            stop_worker()
            yield KeyApi(admin, TestClient(app), postgres_database)
    finally:
        runtime.set_clock(None)
        set_sleeper(None)
        registry.CONNECTORS[:] = original
        registry.load_registry()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture
def account(api: KeyApi, intuit: Any) -> Account:
    return Account(api, intuit)
