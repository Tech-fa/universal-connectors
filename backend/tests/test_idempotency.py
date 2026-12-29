from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer, running_key_api
from psycopg.rows import dict_row

SEND_BODY = {"to": "ada@example.com", "text": "hello"}


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        from fakes.connectors import demo

        demo.send_calls.clear()
        demo.send_sleep = 0.0
        demo.send_fail = False
        demo.send_code = None
        demo.send_hold = None
        demo.send_entered = None
        yield running
        demo.send_calls.clear()
        demo.send_sleep = 0.0
        demo.send_fail = False
        demo.send_code = None
        demo.send_hold = None
        demo.send_entered = None


def _writer(api: KeyApi) -> tuple[str, dict[str, str]]:
    integration_id = api.create_integration("demo")
    key = api.create_key("all", ("read", "write"))
    return integration_id, bearer(key)


def _send(
    api: KeyApi,
    integration_id: str,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    idempotency_key: str | None = "send-1",
) -> httpx.Response:
    sent = dict(headers)
    if idempotency_key is not None:
        sent["Idempotency-Key"] = idempotency_key
    response: httpx.Response = api.anonymous.post(
        f"/demo-integration/{integration_id}/send",
        json=SEND_BODY if body is None else body,
        headers=sent,
    )
    return response


def _error_code(response: httpx.Response) -> str:
    payload = response.json()
    error = payload.get("error") if isinstance(payload, dict) else None
    assert isinstance(error, dict), payload
    code: str = error["code"]
    return code


def test_replay(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    first = _send(api, integration_id, headers)
    second = _send(api, integration_id, headers)

    assert first.status_code == 200, first.text
    assert second.status_code == first.status_code
    assert second.json() == first.json()
    assert len(demo.send_calls) == 1


def test_conflict(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    first = _send(api, integration_id, headers)
    conflict = _send(api, integration_id, headers, body={"to": "other@example.com", "text": "hello"})

    assert first.status_code == 200, first.text
    assert conflict.status_code == 409, conflict.text
    assert _error_code(conflict) == "idempotency_key_reused"
    assert len(demo.send_calls) == 1


def test_parallel(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    demo.send_sleep = 0.4

    def send() -> httpx.Response:
        return _send(api, integration_id, headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(send)
        second = pool.submit(send)
        responses = [first.result(), second.result()]

    assert len(demo.send_calls) == 1
    statuses = sorted(response.status_code for response in responses)
    assert statuses[0] == 200
    assert statuses[1] in {200, 409}
    if statuses[1] == 409:
        refused = next(response for response in responses if response.status_code == 409)
        assert _error_code(refused) == "idempotency_in_progress"
    else:
        assert responses[0].json() == responses[1].json()


def test_expiry(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    first = _send(api, integration_id, headers)
    assert first.status_code == 200, first.text
    assert len(demo.send_calls) == 1

    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE idempotency_keys SET created_at = %s",
            (datetime.now(timezone.utc) - timedelta(hours=25),),
        )

    again = _send(api, integration_id, headers)
    assert again.status_code == 200, again.text
    assert len(demo.send_calls) == 2


def test_in_progress(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    demo.send_entered = threading.Event()
    demo.send_hold = threading.Event()

    def send() -> httpx.Response:
        return _send(api, integration_id, headers)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(send)
        assert demo.send_entered.wait(timeout=5)
        blocked = _send(api, integration_id, headers)
        demo.send_hold.set()
        first = pending.result()

    assert first.status_code == 200, first.text
    assert blocked.status_code == 409, blocked.text
    assert _error_code(blocked) == "idempotency_in_progress"
    assert len(demo.send_calls) == 1


def test_without_header_runs_every_time(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    first = _send(api, integration_id, headers, idempotency_key=None)
    second = _send(api, integration_id, headers, idempotency_key=None)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert len(demo.send_calls) == 2


def test_two_callers_may_use_the_same_key_text(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id = api.create_integration("demo")
    first_key = bearer(api.create_key("all", ("read", "write")))
    second_key = bearer(api.create_key("all", ("read", "write")))

    first = _send(api, integration_id, first_key)
    second = _send(api, integration_id, second_key)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert len(demo.send_calls) == 2


def test_rate_limited_is_not_stored(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    demo.send_code = "rate_limited"
    limited = _send(api, integration_id, headers)
    assert limited.status_code == 429, limited.text
    assert _error_code(limited) == "rate_limited"
    assert demo.send_calls == []

    demo.send_code = None
    retry = _send(api, integration_id, headers)
    assert retry.status_code == 200, retry.text
    assert len(demo.send_calls) == 1


def test_disconnected_is_not_stored(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    demo.send_code = "integration_disconnected"
    refused = _send(api, integration_id, headers)
    assert refused.status_code == 409, refused.text
    assert _error_code(refused) == "integration_disconnected"
    assert demo.send_calls == []

    demo.send_code = None
    retry = _send(api, integration_id, headers)
    assert retry.status_code == 200, retry.text
    assert len(demo.send_calls) == 1


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("integration_paused", 409),
        ("integration_not_ready", 409),
        ("provider_scope_missing", 403),
    ],
)
def test_retry_later_answer_is_not_stored(api: KeyApi, code: str, status: int) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    demo.send_code = code
    refused = _send(api, integration_id, headers)
    assert refused.status_code == status, refused.text
    assert _error_code(refused) == code
    assert demo.send_calls == []

    demo.send_code = None
    retry = _send(api, integration_id, headers)
    assert retry.status_code == 200, retry.text
    assert len(demo.send_calls) == 1


def test_conflict_is_stored(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    demo.send_code = "conflict"
    first = _send(api, integration_id, headers)
    demo.send_code = None
    retry = _send(api, integration_id, headers)

    assert first.status_code == 409, first.text
    assert _error_code(first) == "conflict"
    assert retry.status_code == 409, retry.text
    assert retry.json() == first.json()
    assert demo.send_calls == []


def test_invalid_request_is_stored(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    demo.send_code = "invalid_request"
    first = _send(api, integration_id, headers)
    demo.send_code = None
    retry = _send(api, integration_id, headers)

    assert first.status_code == 400, first.text
    assert retry.status_code == 400, retry.text
    assert retry.json() == first.json()
    assert demo.send_calls == []


def test_server_error_is_not_stored(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id, headers = _writer(api)
    demo.send_fail = True
    crashing = TestClient(api.admin.app, raise_server_exceptions=False)
    failed = crashing.post(
        f"/demo-integration/{integration_id}/send",
        json=SEND_BODY,
        headers={**headers, "Idempotency-Key": "send-1"},
    )
    assert failed.status_code == 500, failed.text

    demo.send_fail = False
    retry = _send(api, integration_id, headers)
    assert retry.status_code == 200, retry.text
    assert len(demo.send_calls) == 1


def test_secret_endpoints_refuse_the_header(api: KeyApi) -> None:
    created = api.admin.post(
        "/api/keys",
        json={"name": "bot", "scopes": {"integrations": "all", "permissions": ["read"]}},
        headers={**api.csrf, "Idempotency-Key": "create-1"},
    )
    assert created.status_code == 400, created.text
    assert _error_code(created) == "invalid_request"

    key = api.create_key("all", ("manage",))
    rotated = api.admin.post(
        f"/api/keys/{key['id']}/rotate",
        json={"grace_days": 0},
        headers={**api.csrf, "Idempotency-Key": "rotate-1"},
    )
    assert rotated.status_code == 400, rotated.text
    assert _error_code(rotated) == "invalid_request"
    assert "key" not in rotated.json()


def test_core_write_replays(api: KeyApi) -> None:
    key = bearer(api.create_key("all", ("manage",)))
    body = {"connector_slug": "demo", "settings": {"account_name": "acme", "api_token": "token-value", "region": "us"}}
    headers = {**key, "Idempotency-Key": "save-1"}
    first = api.anonymous.post("/api/integrations", json=body, headers=headers)
    second = api.anonymous.post("/api/integrations", json=body, headers=headers)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    with psycopg.connect(api.database_url) as connection:
        count = connection.execute("SELECT count(*) FROM integrations").fetchone()
    assert count is not None and count[0] == 1


def retention_jobs(api: KeyApi, status: str) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url, row_factory=dict_row) as connection:
        return connection.execute(
            "SELECT * FROM jobs WHERE type = 'idempotency.retention' AND status = %s", (status,)
        ).fetchall()


def wait_for_finished_runs(api: KeyApi, count: int) -> None:
    deadline = time.time() + 5
    while time.time() < deadline:
        if len(retention_jobs(api, "succeeded")) >= count:
            return
        time.sleep(0.05)
    raise AssertionError(f"{count} idempotency retention jobs did not finish")


def test_retention_removes_old_rows(api: KeyApi) -> None:
    from app.idempotency import RETENTION_JOB
    from app.jobs import enqueue

    integration_id, headers = _writer(api)
    assert _send(api, integration_id, headers).status_code == 200
    wait_for_finished_runs(api, 1)

    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE idempotency_keys SET created_at = %s",
            (datetime.now(timezone.utc) - timedelta(hours=25),),
        )

    enqueue(RETENTION_JOB)
    wait_for_finished_runs(api, 2)
    with psycopg.connect(api.database_url) as connection:
        remaining = connection.execute("SELECT count(*) FROM idempotency_keys").fetchone()
    assert remaining is not None and remaining[0] == 0
