from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi

from conftest import admin_environ, reset_database
from github.helpers import NOW, Account, set_now


@pytest.fixture
def provider() -> Iterator[Any]:
    """A repository with an issue and a pull request, and one with an issue."""

    from fakes.github import OPS, FakeGitHub

    running = FakeGitHub(NOW).start()
    running.add_issue(1, "Checkout fails on mobile")
    running.add_pull_request(2, "Fix the checkout")
    running.add_issue(1, "Replace the server", OPS)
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

    from app.connectors import github, registry
    from app.connectors.github.client import set_sleeper
    from app.jobs.worker import stop_worker
    from app.kit import runtime
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    github.point_at(provider.base_url)
    set_sleeper(waits.append)
    set_now(NOW)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.github"]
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
