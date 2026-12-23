from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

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
            client.csrf_token = sign_in(client)  # type: ignore[attr-defined]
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


def _save_demo(client: TestClient, settings: dict[str, Any]) -> Any:
    return client.post(
        "/api/integrations",
        json={"connector_slug": "demo", "settings": settings},
        headers={"X-CSRF-Token": client.csrf_token},  # type: ignore[attr-defined]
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
    response = integration_client.post(
        f"/api/integrations/{integration_id}/test",
        headers={"X-CSRF-Token": integration_client.csrf_token},  # type: ignore[attr-defined]
    )
    assert response.status_code == 200
    body = response.json()
    if body.get("ok") is True:
        _assert_ok(body)
    else:
        _assert_problems(body)
        assert body.get("ok") is False
    assert len(calls) == 1
