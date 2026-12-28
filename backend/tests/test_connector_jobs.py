from __future__ import annotations

import sys
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psycopg
import pytest
from key_auth import KeyApi, bearer, running_key_api

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

WAIT_SECONDS = 8.0


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    from fakes.connectors import demo

    demo.reset_sync_fakes()
    with running_key_api(postgres_database) as running:
        demo.reset_sync_fakes()
        yield running
        demo.reset_sync_fakes()


def _manage(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read", "manage")))


def _read(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read",)))


def _sync(api: KeyApi, integration_id: str, *, mode: str, headers: dict[str, str]) -> Any:
    return api.anonymous.post(
        f"/api/integrations/{integration_id}/sync",
        json={"resource": "message", "mode": mode},
        headers=headers,
    )


def _runs(api: KeyApi, integration_id: str) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url) as connection:
        rows = connection.execute(
            """
            SELECT id, job_type, resource, mode, status, attempt, started_at, ended_at,
                   records_added, records_updated, records_deleted, error, job_id, created_at
            FROM sync_runs
            WHERE integration_id = %s
            ORDER BY created_at, attempt
            """,
            (integration_id,),
        ).fetchall()
    return [
        {
            "id": row[0],
            "job_type": row[1],
            "resource": row[2],
            "mode": row[3],
            "status": row[4],
            "attempt": row[5],
            "started_at": row[6],
            "ended_at": row[7],
            "records_added": row[8],
            "records_updated": row[9],
            "records_deleted": row[10],
            "error": row[11],
            "job_id": row[12],
            "created_at": row[13],
        }
        for row in rows
    ]


def _wait_for_runs(
    api: KeyApi,
    integration_id: str,
    *,
    count: int,
    status: str | None = None,
    timeout: float = WAIT_SECONDS,
) -> list[dict[str, Any]]:
    deadline = time.time() + timeout
    last: list[dict[str, Any]] = []
    while time.time() < deadline:
        last = _runs(api, integration_id)
        finished = [row for row in last if status is None or row["status"] == status]
        if status is None and len(last) >= count:
            return last
        if status is not None and len(finished) >= count:
            return last
        time.sleep(0.1)
    raise AssertionError(f"wanted {count} runs status={status}; last={last}")


def _records(api: KeyApi, integration_id: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(api.database_url) as connection:
        return connection.execute(
            """
            SELECT external_id, data, deleted_at
            FROM records
            WHERE integration_id = %s
            ORDER BY external_id
            """,
            (integration_id,),
        ).fetchall()


def _position(api: KeyApi, integration_id: str) -> Any:
    with psycopg.connect(api.database_url) as connection:
        row = connection.execute(
            """
            SELECT position FROM sync_state
            WHERE integration_id = %s AND resource = %s
            """,
            (integration_id, "message"),
        ).fetchone()
    return None if row is None else row[0]


def _job_run_at(api: KeyApi, job_id: uuid.UUID) -> datetime:
    with psycopg.connect(api.database_url) as connection:
        row = connection.execute("SELECT run_at FROM jobs WHERE id = %s", (job_id,)).fetchone()
    assert row is not None
    value: datetime = row[0]
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _run_due_jobs_now(api: KeyApi, integration_id: str) -> None:
    now = datetime.now(timezone.utc)
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            """
            UPDATE jobs
            SET run_at = %s, updated_at = %s
            WHERE id IN (
                SELECT job_id FROM sync_runs
                WHERE integration_id = %s AND status = 'queued' AND job_id IS NOT NULL
            )
            """,
            (now, now, integration_id),
        )
        connection.commit()


def test_run_recorded(api: KeyApi) -> None:
    from fakes.connectors import demo

    headers = _manage(api)
    integration_id = api.create_integration("demo")
    started = _sync(api, integration_id, mode="incremental", headers=headers)
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    uuid.UUID(run_id)

    runs = _wait_for_runs(api, integration_id, count=1, status="succeeded")
    run = next(row for row in runs if str(row["id"]) == run_id)
    assert run["started_at"] is not None
    assert run["ended_at"] is not None
    assert run["ended_at"] >= run["started_at"]
    assert run["status"] == "succeeded"
    assert run["records_added"] == 2
    assert run["records_updated"] == 0
    assert run["records_deleted"] == 0
    assert run["error"] is None
    stored = _records(api, integration_id)
    assert [row[0] for row in stored] == ["m-1", "m-2"]
    assert all(row[2] is None for row in stored)

    demo.provider_messages[0]["subject"] = "Hello edited"
    demo.provider_messages.append(
        {
            "id": "m-3",
            "subject": "Third",
            "body": "New",
            "size": 4,
            "unread": False,
            "sent_at": "2026-01-02T05:06:07Z",
            "labels": ["inbox"],
        }
    )
    second = _sync(api, integration_id, mode="incremental", headers=headers)
    assert second.status_code == 202, second.text
    runs = _wait_for_runs(api, integration_id, count=2, status="succeeded")
    latest = next(row for row in runs if str(row["id"]) == second.json()["run_id"])
    assert latest["records_added"] == 1
    assert latest["records_updated"] == 1
    assert latest["records_deleted"] == 0


def test_retry_and_rate_limit(api: KeyApi) -> None:
    from fakes.connectors import demo

    headers = _manage(api)
    integration_id = api.create_integration("demo")
    demo.fail_times = 2
    started = _sync(api, integration_id, mode="incremental", headers=headers)
    assert started.status_code == 202, started.text

    waits: list[float] = []
    for expected_attempt in (1, 2):
        runs = _wait_for_runs(api, integration_id, count=expected_attempt, status="failed")
        failed = [row for row in runs if row["status"] == "failed"]
        assert len(failed) == expected_attempt
        retry = None
        deadline = time.time() + WAIT_SECONDS
        while time.time() < deadline:
            queued = [
                row
                for row in _runs(api, integration_id)
                if row["status"] == "queued" and row["job_id"] is not None
            ]
            if queued:
                retry = queued[-1]
                break
            time.sleep(0.05)
        assert retry is not None, "a retry should be queued after a failure"
        run_at = _job_run_at(api, retry["job_id"])
        delay = (run_at - datetime.now(timezone.utc)).total_seconds()
        waits.append(delay)
        _run_due_jobs_now(api, integration_id)

    runs = _wait_for_runs(api, integration_id, count=1, status="succeeded")
    tries = [row for row in runs if row["job_type"] == "demo.sync"]
    assert len(tries) == 3
    assert [row["attempt"] for row in tries] == [1, 2, 3]
    assert tries[-1]["status"] == "succeeded"
    assert waits[0] > 30
    assert waits[1] > waits[0]
    assert waits[1] > 90

    demo.reset_sync_fakes()
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=2)
    demo.rate_limit_until = retry_at
    limited_id = api.create_integration("demo")
    limited = _sync(api, limited_id, mode="incremental", headers=headers)
    assert limited.status_code == 202, limited.text
    _wait_for_runs(api, limited_id, count=1, status="failed")
    demo.rate_limit_until = None

    other = _sync(api, limited_id, mode="full", headers=headers)
    assert other.status_code == 202, other.text
    time.sleep(0.6)
    before = [
        row
        for row in _runs(api, limited_id)
        if row["started_at"] is not None and row["started_at"] < retry_at and row["attempt"] >= 1
    ]
    started_before_retry = [
        row
        for row in _runs(api, limited_id)
        if row["started_at"] is not None
        and row["started_at"] > retry_at - timedelta(seconds=2)
        and row["started_at"] < retry_at
        and str(row["id"]) != limited.json()["run_id"]
    ]
    assert started_before_retry == []
    assert before  # the first 429 run did start, then jobs paused

    remaining = (retry_at - datetime.now(timezone.utc)).total_seconds()
    if remaining > 0:
        time.sleep(remaining + 0.3)
    _run_due_jobs_now(api, limited_id)
    after = _wait_for_runs(api, limited_id, count=1, status="succeeded", timeout=WAIT_SECONDS)
    assert any(row["status"] == "succeeded" for row in after)


def test_position_after_records(api: KeyApi) -> None:
    from fakes.connectors import demo

    headers = _manage(api)
    clean_id = api.create_integration("demo")
    clean = _sync(api, clean_id, mode="incremental", headers=headers)
    assert clean.status_code == 202, clean.text
    _wait_for_runs(api, clean_id, count=1, status="succeeded")
    clean_records = [(row[0], row[1], row[2]) for row in _records(api, clean_id)]
    assert _position(api, clean_id) is not None

    demo.crash_before_position = True
    crash_id = api.create_integration("demo")
    crashed = _sync(api, crash_id, mode="incremental", headers=headers)
    assert crashed.status_code == 202, crashed.text
    _wait_for_runs(api, crash_id, count=1, status="failed")
    crashed_records = _records(api, crash_id)
    assert [row[0] for row in crashed_records] == ["m-1", "m-2"]
    assert _position(api, crash_id) is None

    demo.crash_before_position = False
    _run_due_jobs_now(api, crash_id)
    _wait_for_runs(api, crash_id, count=1, status="succeeded")
    recovered = [(row[0], row[1], row[2]) for row in _records(api, crash_id)]
    assert recovered == clean_records
    assert _position(api, crash_id) is not None
    assert len(_records(api, crash_id)) == 2


def test_sync_now(api: KeyApi) -> None:
    from fakes.connectors import demo

    headers = _manage(api)
    reader = _read(api)
    integration_id = api.create_integration("demo")

    incremental = _sync(api, integration_id, mode="incremental", headers=headers)
    assert incremental.status_code == 202, incremental.text
    assert uuid.UUID(incremental.json()["run_id"])
    _wait_for_runs(api, integration_id, count=1, status="succeeded")

    demo.provider_messages[:] = [demo.provider_messages[0]]
    full = _sync(api, integration_id, mode="full", headers=headers)
    assert full.status_code == 202, full.text
    assert uuid.UUID(full.json()["run_id"])
    runs = _wait_for_runs(api, integration_id, count=2, status="succeeded")
    full_run = next(row for row in runs if str(row["id"]) == full.json()["run_id"])
    assert full_run["mode"] == "full"
    stored = {row[0]: row[2] for row in _records(api, integration_id)}
    assert stored["m-1"] is None
    assert stored["m-2"] is not None
    assert full_run["records_deleted"] == 1

    refused = _sync(api, integration_id, mode="incremental", headers=reader)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "scope_missing"


def test_full_sync_needs_backfill_job(api: KeyApi) -> None:
    headers = _manage(api)
    extra_id = api.create_integration("extra")
    refused = api.anonymous.post(
        f"/api/integrations/{extra_id}/sync",
        json={"resource": "row", "mode": "full"},
        headers=headers,
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["error"]["code"] == "invalid_request"


def test_lost_run_and_retry_recover(api: KeyApi) -> None:
    headers = _manage(api)
    integration_id = api.create_integration("demo")
    started = _sync(api, integration_id, mode="incremental", headers=headers)
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    _wait_for_runs(api, integration_id, count=1, status="succeeded")

    with psycopg.connect(api.database_url) as connection:
        job_id = connection.execute("SELECT job_id FROM sync_runs WHERE id = %s", (run_id,)).fetchone()
        assert job_id is not None
        connection.execute(
            "UPDATE jobs SET status = 'queued', run_at = %s, updated_at = %s WHERE id = %s",
            (datetime.now(timezone.utc), datetime.now(timezone.utc), job_id[0]),
        )
        connection.commit()
    time.sleep(0.8)
    with psycopg.connect(api.database_url) as connection:
        row = connection.execute(
            "SELECT status, records_added, records_updated FROM sync_runs WHERE id = %s",
            (run_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "succeeded"
    assert row[1] == 2
    assert row[2] == 0

    orphan_id = uuid.uuid4()
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            """
            INSERT INTO sync_runs (
                id, integration_id, job_type, resource, mode, status, attempt,
                records_added, records_updated, records_deleted, created_at
            ) VALUES (%s, %s, 'demo.sync', 'message', 'incremental', 'queued', 1, 0, 0, 0, %s)
            """,
            (orphan_id, integration_id, datetime.now(timezone.utc)),
        )
        connection.commit()
    deadline = time.time() + WAIT_SECONDS
    recovered = None
    while time.time() < deadline:
        with psycopg.connect(api.database_url) as connection:
            recovered = connection.execute(
                "SELECT status, job_id FROM sync_runs WHERE id = %s",
                (orphan_id,),
            ).fetchone()
        if recovered is not None and recovered[0] == "succeeded" and recovered[1] is not None:
            break
        time.sleep(0.1)
    assert recovered is not None
    assert recovered[0] == "succeeded"
    assert recovered[1] is not None

    running_id = uuid.uuid4()
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            """
            INSERT INTO sync_runs (
                id, integration_id, job_type, resource, mode, status, attempt,
                records_added, records_updated, records_deleted, started_at, created_at
            ) VALUES (%s, %s, 'demo.sync', 'message', 'incremental', 'running', 1, 0, 0, 0, %s, %s)
            """,
            (running_id, integration_id, datetime.now(timezone.utc), datetime.now(timezone.utc)),
        )
        connection.commit()
    deadline = time.time() + WAIT_SECONDS
    recovered_running = None
    while time.time() < deadline:
        with psycopg.connect(api.database_url) as connection:
            recovered_running = connection.execute(
                "SELECT status, job_id FROM sync_runs WHERE id = %s",
                (running_id,),
            ).fetchone()
        if recovered_running is not None and recovered_running[0] == "succeeded" and recovered_running[1] is not None:
            break
        time.sleep(0.1)
    assert recovered_running is not None
    assert recovered_running[0] == "succeeded"
    assert recovered_running[1] is not None

    from fakes.connectors import demo

    retry_id = api.create_integration("demo")
    demo.fail_times = 1
    failed = _sync(api, retry_id, mode="incremental", headers=headers)
    assert failed.status_code == 202, failed.text
    _wait_for_runs(api, retry_id, count=1, status="failed")
    with psycopg.connect(api.database_url) as connection:
        queued = connection.execute(
            "SELECT id, job_id FROM sync_runs WHERE integration_id = %s AND status = 'queued'",
            (retry_id,),
        ).fetchall()
        for queued_id, queued_job in queued:
            connection.execute("DELETE FROM sync_runs WHERE id = %s", (queued_id,))
            if queued_job is not None:
                connection.execute("DELETE FROM jobs WHERE id = %s", (queued_job,))
        connection.commit()
    demo.fail_times = 0
    deadline = time.time() + WAIT_SECONDS
    queued_retry = False
    while time.time() < deadline:
        if any(row["status"] == "queued" for row in _runs(api, retry_id)):
            queued_retry = True
            break
        time.sleep(0.1)
    assert queued_retry, "a lost retry should be queued again"
    _run_due_jobs_now(api, retry_id)
    recovered_retry = _wait_for_runs(api, retry_id, count=1, status="succeeded")
    assert any(row["status"] == "succeeded" for row in recovered_retry)


def test_list_sync_runs(api: KeyApi) -> None:
    headers = _manage(api)
    integration_id = api.create_integration("demo")
    started = _sync(api, integration_id, mode="incremental", headers=headers)
    assert started.status_code == 202, started.text
    listed = api.anonymous.get(
        f"/api/integrations/{integration_id}/sync-runs",
        headers=_read(api),
    )
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert items
    assert items[0]["id"] == started.json()["run_id"]
    assert items[0]["resource"] == "message"
    assert items[0]["mode"] == "incremental"
