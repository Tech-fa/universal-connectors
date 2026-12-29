from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi

from conftest import admin_environ, reset_database
from google_calendar.helpers import EMAIL, NOW, TEAM, Account, set_now


@pytest.fixture
def google() -> Iterator[Any]:
    from fakes.google import FakeGoogle

    running = FakeGoogle().start()
    running.email = EMAIL
    running.calendar.add_calendar(EMAIL, summary="Ada Lovelace", primary=True)
    running.calendar.add_calendar(TEAM, summary="Team", accessRole="reader")
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def waits() -> list[float]:
    """How long the client would have waited between tries."""

    return []


@pytest.fixture
def api(postgres_database: str, google: Any, waits: list[float]) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = {**admin_environ(), "DATABASE_URL": postgres_database}
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import google_calendar, registry
    from app.connectors.google_calendar.client import set_sleeper
    from app.jobs.worker import stop_worker
    from app.kit import runtime
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    google_calendar.point_at(google.base_url)
    set_sleeper(waits.append)
    set_now(NOW)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.google_calendar"]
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
def account(api: KeyApi, google: Any) -> Account:
    return Account(api, google)
