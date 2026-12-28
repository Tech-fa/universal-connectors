from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from key_auth import KeyApi, bearer, running_key_api

KINDS = ("status", "runs", "calls")


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _read(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read",)))


def _activity(api: KeyApi, integration_id: str, kind: str, **params: Any) -> Any:
    return api.anonymous.get(
        f"/api/integrations/{integration_id}/activity",
        params={"kind": kind, **params},
        headers=_read(api),
    )


def _insert_status(
    api: KeyApi,
    integration_id: str,
    *,
    changed_at: datetime,
    new_status: str,
    reason: str,
    old_status: str | None = "active",
    fix_hint: str | None = None,
) -> str:
    row_id = uuid.uuid4()
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            """
            INSERT INTO integration_status_history
                (id, integration_id, old_status, new_status, reason, fix_hint, changed_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (row_id, integration_id, old_status, new_status, reason, fix_hint, changed_at),
        )
    return str(row_id)


def _insert_run(
    api: KeyApi,
    integration_id: str,
    *,
    created_at: datetime,
    status: str,
    error: str | None = None,
    added: int = 0,
    updated: int = 0,
    deleted: int = 0,
) -> str:
    row_id = uuid.uuid4()
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            """
            INSERT INTO sync_runs (
                id, integration_id, job_type, resource, mode, status, attempt,
                started_at, ended_at, records_added, records_updated, records_deleted,
                error, job_id, created_at
            )
            VALUES (%s, %s, 'demo.incremental', 'message', 'incremental', %s, 1,
                    %s, %s, %s, %s, %s, %s, NULL, %s)
            """,
            (
                row_id,
                integration_id,
                status,
                created_at,
                created_at,
                added,
                updated,
                deleted,
                error,
                created_at,
            ),
        )
    return str(row_id)


def _insert_call(
    api: KeyApi,
    integration_id: str,
    *,
    time: datetime,
    status: int,
    path: str,
) -> str:
    row_id = uuid.uuid4()
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            """
            INSERT INTO api_call_log
                (id, time, key_id, integration_id, method, path, status, duration_ms, request_id)
            VALUES (%s, %s, NULL, %s, 'GET', %s, %s, 4, %s)
            """,
            (row_id, time, integration_id, path, status, f"req-{row_id}"),
        )
    return str(row_id)


def test_kinds(api: KeyApi) -> None:
    mine = api.create_integration("demo")
    other = api.create_integration("demo")
    now = datetime.now(timezone.utc)

    mine_status_old = _insert_status(
        api, mine, changed_at=now - timedelta(minutes=2), new_status="paused", reason="Paused by a user."
    )
    mine_status_new = _insert_status(
        api,
        mine,
        changed_at=now - timedelta(minutes=1),
        new_status="error",
        reason="The connection test failed.",
        fix_hint="Correct the saved settings and run the test again.",
    )
    other_status = _insert_status(
        api, other, changed_at=now, new_status="paused", reason="Other integration paused."
    )

    mine_run_old = _insert_run(
        api, mine, created_at=now - timedelta(minutes=2), status="succeeded", added=2, updated=1, deleted=0
    )
    mine_run_new = _insert_run(
        api,
        mine,
        created_at=now - timedelta(minutes=1),
        status="failed",
        error="temporary demo failure",
        added=0,
        updated=0,
        deleted=0,
    )
    other_run = _insert_run(api, other, created_at=now, status="succeeded", added=9)

    mine_call_old = _insert_call(
        api, mine, time=now - timedelta(minutes=2), status=200, path=f"/demo-integration/{mine}/ping"
    )
    mine_call_new = _insert_call(
        api, mine, time=now - timedelta(minutes=1), status=500, path=f"/demo-integration/{mine}/send"
    )
    other_call = _insert_call(
        api, other, time=now, status=200, path=f"/demo-integration/{other}/ping"
    )

    expected = {
        "status": [mine_status_new, mine_status_old],
        "runs": [mine_run_new, mine_run_old],
        "calls": [mine_call_new, mine_call_old],
    }
    foreign = {
        "status": other_status,
        "runs": other_run,
        "calls": other_call,
    }

    for kind in KINDS:
        response = _activity(api, mine, kind)
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"items", "next_cursor"}
        ids = [item["id"] for item in body["items"]]
        assert foreign[kind] not in ids
        ours = [item_id for item_id in ids if item_id in expected[kind]]
        assert ours == expected[kind]
        if kind == "status":
            newest = next(item for item in body["items"] if item["id"] == mine_status_new)
            assert newest["reason"] == "The connection test failed."
            assert newest["fix_hint"] == "Correct the saved settings and run the test again."
        if kind == "runs":
            failed = next(item for item in body["items"] if item["id"] == mine_run_new)
            assert failed["records_added"] == 0
            assert failed["records_updated"] == 0
            assert failed["records_deleted"] == 0
            assert failed["error"] == "temporary demo failure"
            assert failed["hint"]
            succeeded = next(item for item in body["items"] if item["id"] == mine_run_old)
            assert succeeded["records_added"] == 2
            assert succeeded["records_updated"] == 1
            assert succeeded["started_at"]
            assert succeeded["ended_at"]
        if kind == "calls":
            newest = next(item for item in body["items"] if item["id"] == mine_call_new)
            assert newest["integration_id"] == mine
            assert newest["status"] == 500
            assert newest["path"] == f"/demo-integration/{mine}/send"


def test_errors_only(api: KeyApi) -> None:
    mine = api.create_integration("demo")
    now = datetime.now(timezone.utc)
    error_status = _insert_status(
        api, mine, changed_at=now, new_status="error", reason="The connection test failed."
    )
    _insert_status(api, mine, changed_at=now - timedelta(minutes=1), new_status="paused", reason="Paused.")
    failed_run = _insert_run(
        api, mine, created_at=now, status="failed", error="temporary demo failure"
    )
    _insert_run(api, mine, created_at=now - timedelta(minutes=1), status="succeeded", added=1)
    failed_call = _insert_call(api, mine, time=now, status=503, path=f"/demo-integration/{mine}/ping")
    _insert_call(api, mine, time=now - timedelta(minutes=1), status=200, path=f"/demo-integration/{mine}/ok")

    status_ids = [item["id"] for item in _activity(api, mine, "status", errors=True).json()["items"]]
    run_ids = [item["id"] for item in _activity(api, mine, "runs", errors=True).json()["items"]]
    call_ids = [item["id"] for item in _activity(api, mine, "calls", errors=True).json()["items"]]
    assert error_status in status_ids
    assert all(
        item["new_status"] == "error" for item in _activity(api, mine, "status", errors=True).json()["items"]
    )
    assert run_ids == [failed_run]
    assert call_ids == [failed_call]


def test_activity_needs_read(api: KeyApi) -> None:
    integration_id = api.create_integration("demo")
    missing = api.anonymous.get(
        f"/api/integrations/{integration_id}/activity",
        params={"kind": "status"},
    )
    assert missing.status_code == 401
    manage_only = bearer(api.create_key("all", ("manage",)))
    refused = api.anonymous.get(
        f"/api/integrations/{integration_id}/activity",
        params={"kind": "runs"},
        headers=manage_only,
    )
    assert refused.status_code == 403
    unknown = api.anonymous.get(
        f"/api/integrations/{uuid.uuid4()}/activity",
        params={"kind": "calls"},
        headers=_read(api),
    )
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "integration_not_found"
