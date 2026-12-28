from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import admin_environ, reset_database

OAUTH_SETTINGS = {"client_id": "oauth-client-uc54", "client_secret": "oauth-client-secret-uc54"}
WAIT_SECONDS = 12.0


@pytest.fixture
def provider() -> Iterator[Any]:
    from fakes.oauth_provider import FakeOAuthProvider

    running = FakeOAuthProvider().start()
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def api(postgres_database: str, provider: Any) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from fakes.connectors import oauthdemo

    from app.connectors import registry
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    oauthdemo.reset_delete_fakes()
    oauthdemo.point_at(provider.authorize_url, provider.token_url, provider.revoke_url, provider.stop_url)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["fakes.connectors.oauthdemo"]
    try:
        with TestClient(app) as admin:
            yield KeyApi(admin, TestClient(app), postgres_database)
    finally:
        if oauthdemo.job_hold is not None:
            oauthdemo.job_hold.set()
        oauthdemo.reset_delete_fakes()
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


def _create(api: KeyApi, headers: dict[str, str], name: str = "OAuth") -> dict[str, Any]:
    response = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "oauthdemo", "name": name, "settings": OAUTH_SETTINGS},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _connect(api: KeyApi, headers: dict[str, str], integration_id: str) -> None:
    started = api.anonymous.post(f"/api/integrations/{integration_id}/connect", headers=headers)
    assert started.status_code == 200, started.text
    authorize_url = started.json()["authorization_url"]
    jumped = httpx.get(authorize_url, follow_redirects=False, timeout=5.0)
    assert jumped.status_code == 302, jumped.text
    location = jumped.headers["location"]
    parsed = urlparse(location)
    callback = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    finished = api.anonymous.get(callback, headers=headers, follow_redirects=False)
    assert finished.status_code == 302, finished.text
    assert "oauth=connected" in finished.headers["location"]
    read = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert read.status_code == 200, read.text
    assert read.json()["status"] == "active"


def _insert_record(database_url: str, integration_id: str, external_id: str) -> None:
    now = datetime.now(timezone.utc)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO records (
                id, integration_id, resource_type, external_id, data, schema_version,
                provider_updated_at, created_at, updated_at, deleted_at
            )
            VALUES (%s, %s, %s, %s, %s::jsonb, 1, NULL, %s, %s, NULL)
            """,
            (
                uuid.uuid4(),
                integration_id,
                "item",
                external_id,
                '{"id": "%s"}' % external_id,
                now,
                now,
            ),
        )
        connection.commit()


def _record_count(database_url: str, integration_id: str) -> int:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT count(*) FROM records WHERE integration_id = %s",
            (integration_id,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace") + value.hex()
    return str(value)


def _rows_for_id(database_url: str, integration_id: str) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    needle = integration_id.lower()
    with psycopg.connect(database_url) as connection:
        tables = connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
        for (table,) in tables:
            if table == "api_call_log":
                continue
            rows = connection.execute(f'SELECT * FROM "{table}"').fetchall()
            matches = 0
            for row in rows:
                blob = " ".join(_cell_text(value) for value in row).lower()
                if needle in blob:
                    matches += 1
            if matches:
                found.append((table, matches))
    return found


def _wait_until_gone(api: KeyApi, headers: dict[str, str], integration_id: str) -> None:
    deadline = time.time() + WAIT_SECONDS
    last_status = None
    last_code = None
    while time.time() < deadline:
        read = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
        last_code = read.status_code
        if read.status_code == 404:
            return
        if read.status_code == 200:
            last_status = read.json().get("status")
        time.sleep(0.1)
    raise AssertionError(f"integration {integration_id} still present: {last_code} {last_status}")


def _wait_until_running(database_url: str, integration_id: str) -> None:
    deadline = time.time() + WAIT_SECONDS
    last: list[Any] = []
    while time.time() < deadline:
        with psycopg.connect(database_url) as connection:
            last = connection.execute(
                "SELECT status FROM sync_runs WHERE integration_id = %s",
                (integration_id,),
            ).fetchall()
        if any(row[0] == "running" for row in last):
            return
        time.sleep(0.05)
    raise AssertionError(f"job did not start running: {last}")


def test_cleanup(api: KeyApi, provider: Any) -> None:
    from fakes.connectors import oauthdemo

    headers = _manage(api)
    created = _create(api, headers)
    integration_id = created["id"]
    _connect(api, headers, integration_id)
    _insert_record(api.database_url, integration_id, "item-1")
    _insert_record(api.database_url, integration_id, "item-2")

    oauthdemo.job_entered = threading.Event()
    oauthdemo.job_hold = threading.Event()
    started = api.anonymous.post(
        f"/api/integrations/{integration_id}/sync",
        json={"resource": "item", "mode": "incremental"},
        headers=headers,
    )
    assert started.status_code == 202, started.text
    assert oauthdemo.job_entered.wait(timeout=WAIT_SECONDS)
    _wait_until_running(api.database_url, integration_id)

    deleted = api.anonymous.delete(f"/api/integrations/{integration_id}", headers=headers)
    assert deleted.status_code == 202, deleted.text
    blocked = api.anonymous.get(
        f"/oauthdemo-integration/{integration_id}/ping",
        headers=headers,
    )
    assert blocked.status_code == 409, blocked.text

    oauthdemo.job_hold.set()
    _wait_until_gone(api, headers, integration_id)

    leftover = _rows_for_id(api.database_url, integration_id)
    assert leftover == [], leftover
    assert oauthdemo.delete_calls == 1
    assert provider.stop_calls == 1
    assert provider.revoke_calls == 1
    with psycopg.connect(api.database_url) as connection:
        call_log = connection.execute(
            "SELECT count(*) FROM api_call_log WHERE integration_id = %s",
            (integration_id,),
        ).fetchone()
    assert call_log is not None and call_log[0] > 0


def test_provider_down(api: KeyApi, provider: Any, caplog: pytest.LogCaptureFixture) -> None:
    headers = _manage(api)
    created = _create(api, headers)
    integration_id = created["id"]
    _connect(api, headers, integration_id)
    _insert_record(api.database_url, integration_id, "item-1")

    provider.stop()
    caplog.set_level(logging.INFO)
    deleted = api.anonymous.delete(f"/api/integrations/{integration_id}", headers=headers)
    assert deleted.status_code == 202, deleted.text
    _wait_until_gone(api, headers, integration_id)

    leftover = _rows_for_id(api.database_url, integration_id)
    assert leftover == [], leftover
    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "on_delete" in log_text or "revoke" in log_text, log_text


def test_other_kept(api: KeyApi) -> None:
    headers = _manage(api)
    first = _create(api, headers, name="One")
    second = _create(api, headers, name="Two")
    _connect(api, headers, first["id"])
    _connect(api, headers, second["id"])
    _insert_record(api.database_url, first["id"], "a-1")
    _insert_record(api.database_url, first["id"], "a-2")
    _insert_record(api.database_url, second["id"], "b-1")
    _insert_record(api.database_url, second["id"], "b-2")
    _insert_record(api.database_url, second["id"], "b-3")
    before = _record_count(api.database_url, second["id"])
    assert before == 3

    deleted = api.anonymous.delete(f"/api/integrations/{first['id']}", headers=headers)
    assert deleted.status_code == 202, deleted.text
    _wait_until_gone(api, headers, first["id"])

    kept = api.anonymous.get(f"/api/integrations/{second['id']}", headers=headers)
    assert kept.status_code == 200, kept.text
    assert _record_count(api.database_url, second["id"]) == before
    leftover_first = _rows_for_id(api.database_url, first["id"])
    assert leftover_first == [], leftover_first
