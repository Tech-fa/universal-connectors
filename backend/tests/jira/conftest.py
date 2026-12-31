from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi

from conftest import admin_environ, reset_database
from jira.helpers import NOW, Account, set_now


@pytest.fixture
def provider() -> Iterator[Any]:
    """One issue in each project, and a sprint that runs."""

    from fakes.jira import FakeJira

    running = FakeJira(NOW).start()
    running.add_sprint(37, "Sprint 12")
    running.add_issue("1", "WEB-1", "Renew the certificate", customfield_9=[{"id": 37, "name": "Sprint 12"}])
    running.add_issue("2", "OPS-1", "Replace the server")
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def waits() -> list[float]:
    """How long the client would have waited between tries."""

    return []


@pytest.fixture
def api(postgres_database: str, provider: Any, waits: list[float]) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = {**admin_environ(), "DATABASE_URL": postgres_database, "ALLOW_PRIVATE_WEBHOOKS": "true"}
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import jira, registry
    from app.connectors.jira.client import set_sleeper
    from app.jobs.worker import stop_worker
    from app.kit import runtime
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    jira.point_at(provider.base_url)
    set_sleeper(waits.append)
    set_now(NOW)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.jira"]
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
def account(api: KeyApi) -> Account:
    return Account(api)
