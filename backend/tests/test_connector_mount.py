from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import psycopg
import pytest
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        from fakes.connectors import demo

        demo.ping_calls.clear()
        yield running
        demo.ping_calls.clear()


def _ping(api: KeyApi, integration_id: str, key: dict[str, Any]) -> httpx.Response:
    response: httpx.Response = api.anonymous.get(f"/demo-integration/{integration_id}/ping", headers=bearer(key))
    return response


def _set_status(api: KeyApi, integration_id: str, status: str) -> None:
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE integrations SET status = %s WHERE id = %s",
            (status, integration_id),
        )


def _error_code(response: httpx.Response) -> str:
    payload = response.json()
    error = payload.get("error") if isinstance(payload, dict) else None
    assert isinstance(error, dict), payload
    code: str = error["code"]
    return code


def test_handler_receives_context(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id = api.create_integration("demo")
    key = api.create_key("all", ("read",))

    response = _ping(api, integration_id, key)

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok"}
    assert len(demo.ping_calls) == 1
    seen = demo.ping_calls[0]
    assert seen["integration_id"] == integration_id
    assert seen["settings"] == DEMO_SETTINGS
    client = seen["client"]
    assert str(client.integration_id) == integration_id


def test_not_found(api: KeyApi) -> None:
    extra_id = api.create_integration("extra")
    key = api.create_key("all", ("read",))
    unknown_id = str(uuid.uuid4())

    unknown = _ping(api, unknown_id, key)
    wrong_connector = _ping(api, extra_id, key)
    malformed = _ping(api, "not-a-uuid", key)

    assert unknown.status_code == 404, unknown.text
    assert _error_code(unknown) == "integration_not_found"
    assert wrong_connector.status_code == 404, wrong_connector.text
    assert _error_code(wrong_connector) == "integration_not_found"
    assert extra_id not in wrong_connector.text
    assert "extra" not in wrong_connector.text.lower()
    assert malformed.status_code == 404, malformed.text
    assert _error_code(malformed) == "integration_not_found"


def test_paused_and_disconnected(api: KeyApi) -> None:
    paused_id = api.create_integration("demo")
    disconnected_id = api.create_integration("demo")
    key = api.create_key("all", ("read",))
    _set_status(api, paused_id, "paused")
    _set_status(api, disconnected_id, "disconnected")

    paused = _ping(api, paused_id, key)
    disconnected = _ping(api, disconnected_id, key)

    assert paused.status_code == 409, paused.text
    assert _error_code(paused) == "integration_paused"
    assert disconnected.status_code == 409, disconnected.text
    assert _error_code(disconnected) == "integration_disconnected"


def test_scope_forbidden(api: KeyApi) -> None:
    from fakes.connectors import demo

    demo_id = api.create_integration("demo")
    other_id = api.create_integration("demo")
    limited = api.create_key([other_id], ("read",))
    other_connector = api.create_key("extra", ("read",))

    by_id = _ping(api, demo_id, limited)
    by_connector = _ping(api, demo_id, other_connector)

    assert by_id.status_code == 403, by_id.text
    assert by_connector.status_code == 403, by_connector.text
    assert demo.ping_calls == []
