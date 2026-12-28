from __future__ import annotations

import os
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from conftest import TEST_MASTER_KEY, admin_environ, reset_database, sign_in

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

VALID_DEMO_SETTINGS = {
    "account_name": "acme",
    "api_token": "token-value",
    "region": "us",
}
FAIL_DEMO_SETTINGS = {
    "account_name": "fail",
    "api_token": "token-value",
    "region": "us",
}


def _result_from_save(payload: dict[str, Any]) -> dict[str, Any]:
    for key in ("test", "last_test", "connection_test", "result"):
        nested = payload.get(key)
        if isinstance(nested, dict) and "ok" in nested:
            return nested
    if payload.get("ok") is True or payload.get("ok") is False:
        return payload
    raise AssertionError(f"save response has no connection test result: {payload}")


def _assert_ok(result: dict[str, Any]) -> None:
    assert result.get("ok") is True
    assert "problems" not in result or result["problems"] in (None, [])


def _assert_problems(result: dict[str, Any]) -> None:
    assert result.get("ok") is False
    problems = result.get("problems")
    assert isinstance(problems, list) and problems
    for problem in problems:
        assert isinstance(problem, dict)
        assert set(problem) >= {"field", "message", "hint"}
        assert isinstance(problem["field"], str)
        assert problem["message"]
        assert problem["hint"]
    assert any(problem["field"] for problem in problems)


@pytest.fixture
def integration_client(postgres_database: str) -> Iterator[TestClient]:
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
            client.csrf_token = sign_in(client)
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


def _spy_demo_connection_test() -> list[dict[str, Any]]:
    from app.connectors.registry import get_enabled

    loaded = get_enabled("demo")
    assert loaded is not None
    calls: list[dict[str, Any]] = []
    original = loaded.connection_test

    def wrapped(settings: dict[str, Any]) -> Any:
        calls.append(dict(settings))
        return original(settings)

    loaded.connection_test = wrapped
    return calls


def _csrf_headers(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.csrf_token}


def _save_demo(client: TestClient, settings: dict[str, Any]) -> Any:
    return client.post(
        "/api/integrations",
        json={"connector_slug": "demo", "settings": settings},
        headers=_csrf_headers(client),
    )


def _test_integration(client: TestClient, integration_id: str) -> Any:
    return client.post(
        f"/api/integrations/{integration_id}/test",
        headers=_csrf_headers(client),
    )


def test_runs_after_save_ok(integration_client: TestClient) -> None:
    calls = _spy_demo_connection_test()

    response = _save_demo(integration_client, VALID_DEMO_SETTINGS)
    assert response.status_code in {200, 201}
    payload = response.json()
    result = _result_from_save(payload)
    _assert_ok(result)
    assert len(calls) == 1
    assert calls[0]["account_name"] == "acme"

    integration_id = payload.get("id")
    if integration_id:
        from app.db import get_session_factory
        from app.integrations.models import Integration

        session = get_session_factory()()
        try:
            stored = session.get(Integration, integration_id)
            assert stored is not None
            assert stored.last_test is not None
            _assert_ok(stored.last_test)
        finally:
            session.close()


def test_runs_after_save_problems(integration_client: TestClient) -> None:
    calls = _spy_demo_connection_test()

    response = _save_demo(integration_client, FAIL_DEMO_SETTINGS)
    assert response.status_code in {200, 201}
    result = _result_from_save(response.json())
    _assert_problems(result)
    fields = {problem["field"] for problem in result["problems"]}
    assert "account_name" in fields
    assert len(calls) == 1


def test_on_demand(integration_client: TestClient) -> None:
    save = _save_demo(integration_client, VALID_DEMO_SETTINGS)
    assert save.status_code in {200, 201}
    payload = save.json()
    integration_id = payload["id"]

    calls = _spy_demo_connection_test()
    response = _test_integration(integration_client, integration_id)
    assert response.status_code == 200
    body = response.json()
    if body.get("ok") is True:
        _assert_ok(body)
    else:
        _assert_problems(body)
        assert body.get("ok") is False
    assert len(calls) == 1


def _replace_demo_connection_test(replacement: Any) -> None:
    from app.connectors.registry import get_enabled

    loaded = get_enabled("demo")
    assert loaded is not None
    loaded.connection_test = replacement


def _stored_last_test(integration_id: str) -> Any:
    from app.db import get_session_factory
    from app.integrations.models import Integration

    with get_session_factory()() as session:
        stored = session.get(Integration, uuid.UUID(integration_id))
        assert stored is not None
        return stored.last_test


def test_on_demand_stores_new_result(integration_client: TestClient) -> None:
    integration_id = _save_demo(integration_client, VALID_DEMO_SETTINGS).json()["id"]
    problem = {"field": "api_token", "message": "Expired", "hint": "Create a new token"}
    _replace_demo_connection_test(lambda settings: {"ok": False, "problems": [problem]})

    body = _test_integration(integration_client, integration_id).json()

    assert body == {"ok": False, "problems": [problem]}
    assert _stored_last_test(integration_id) == body


def test_connector_error_does_not_leak_settings(integration_client: TestClient) -> None:
    def broken(settings: dict[str, Any]) -> Any:
        raise RuntimeError(f"GET https://provider.test/?token={settings['api_token']}")

    _replace_demo_connection_test(broken)
    result = _save_demo(integration_client, VALID_DEMO_SETTINGS).json()["test"]

    assert result["ok"] is False
    assert "RuntimeError" in result["problems"][0]["message"]
    assert "token-value" not in str(result)


def test_no_database_connection_held_during_test(integration_client: TestClient) -> None:
    from app.db import get_engine
    from app.jobs import stop_worker, worker_running

    # Startup queues the retention jobs, and the worker holds a connection while
    # it claims and runs them. Stop it so the count is only connections held by
    # the save and the on-demand test.
    stop_worker()
    assert not worker_running()

    held: list[int] = []

    def probe(settings: dict[str, Any]) -> dict[str, Any]:
        with get_engine().connect() as connection:
            held.append(
                connection.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE state = 'idle in transaction'"
                        " AND datname = current_database()"
                    )
                ).scalar_one()
            )
        return {"ok": True}

    _replace_demo_connection_test(probe)
    integration_id = _save_demo(integration_client, VALID_DEMO_SETTINGS).json()["id"]
    _test_integration(integration_client, integration_id)

    assert held == [0, 0]


def test_result_for_replaced_settings_is_not_stored(integration_client: TestClient) -> None:
    from app.integrations.store import save_integration

    integration_id = _save_demo(integration_client, VALID_DEMO_SETTINGS).json()["id"]

    def replaced_meanwhile(settings: dict[str, Any]) -> dict[str, Any]:
        _replace_demo_connection_test(lambda new_settings: {"ok": True})
        save_integration("demo", VALID_DEMO_SETTINGS, integration_id=uuid.UUID(integration_id))
        return {"ok": False, "problems": []}

    _replace_demo_connection_test(replaced_meanwhile)
    response = _test_integration(integration_client, integration_id)

    assert response.json()["ok"] is False
    assert _stored_last_test(integration_id) == {"ok": True}


def test_value_postgres_cannot_store_is_rejected(integration_client: TestClient) -> None:
    calls = _spy_demo_connection_test()
    response = _save_demo(integration_client, {**VALID_DEMO_SETTINGS, "notes": "a\x00b"})

    assert response.status_code == 422
    assert calls == []
