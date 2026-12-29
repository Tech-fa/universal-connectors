from __future__ import annotations

import base64
import os
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import admin_environ, reset_database

OAUTH_SETTINGS = {
    "client_id": "gmail-client-uc64",
    "client_secret": "gmail-client-secret-uc64",
}
EMAIL = "store.user@gmail.com"
WAIT_SECONDS = 20.0


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def make_message(
    message_id: str,
    *,
    thread_id: str | None = None,
    subject: str = "Hello",
    sender: str = "ada@example.com",
    to: str = "alan@example.com",
    labels: list[str] | None = None,
    when: datetime | None = None,
    body: str = "Body text",
    unread: bool = False,
    attachment: bool = False,
) -> dict[str, Any]:
    stamp = when or datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    label_ids = list(labels or ["INBOX"])
    if unread and "UNREAD" not in label_ids:
        label_ids.append("UNREAD")
    parts: list[dict[str, Any]]
    mime = "text/plain"
    payload_body: dict[str, Any] = {"size": len(body), "data": _b64(body)}
    if attachment:
        mime = "multipart/mixed"
        payload_body = {"size": 0}
        parts = [
            {
                "partId": "0",
                "mimeType": "text/plain",
                "filename": "",
                "headers": [{"name": "Content-Type", "value": "text/plain; charset=UTF-8"}],
                "body": {"size": len(body), "data": _b64(body)},
            },
            {
                "partId": "1",
                "mimeType": "application/pdf",
                "filename": "file.pdf",
                "headers": [{"name": "Content-Type", "value": "application/pdf"}],
                "body": {"attachmentId": f"att-{message_id}", "size": 32},
            },
        ]
    else:
        parts = []
    payload: dict[str, Any] = {
        "partId": "",
        "mimeType": mime,
        "filename": "",
        "headers": [
            {"name": "From", "value": sender},
            {"name": "To", "value": to},
            {"name": "Subject", "value": subject},
            {"name": "Date", "value": stamp.strftime("%a, %d %b %Y %H:%M:%S +0000")},
            {"name": "Content-Type", "value": f"{mime}; charset=UTF-8"},
        ],
        "body": payload_body,
    }
    if parts:
        payload["parts"] = parts
    return {
        "id": message_id,
        "threadId": thread_id or f"thr-{message_id}",
        "historyId": "2000",
        "labelIds": label_ids,
        "snippet": body[:40],
        "internalDate": str(int(stamp.timestamp() * 1000)),
        "sizeEstimate": 100,
        "payload": payload,
    }


@pytest.fixture
def google() -> Iterator[Any]:
    from fakes.google import FakeGoogle

    running = FakeGoogle().start()
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def api(postgres_database: str, google: Any) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import gmail, registry
    from app.connectors.gmail.client import configure_limiter, reset_limiter
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    gmail.point_at(google.base_url)
    reset_limiter()
    configure_limiter(limit=10_000_000, window_seconds=60, sleeper=lambda _seconds: None)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.gmail"]
    try:
        with TestClient(app) as admin:
            yield KeyApi(admin, TestClient(app), postgres_database)
    finally:
        reset_limiter()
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


def _connect(api: KeyApi, google: Any, settings: dict[str, Any] | None = None) -> tuple[dict[str, str], str]:
    headers = _manage(api)
    google.email = EMAIL
    created = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "gmail", "name": "Gmail", "settings": {**OAUTH_SETTINGS, **(settings or {})}},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    integration_id = created.json()["id"]
    started = api.anonymous.post(f"/api/integrations/{integration_id}/connect", headers=headers)
    assert started.status_code == 200, started.text
    jumped = httpx.get(started.json()["authorization_url"], follow_redirects=False, timeout=5.0)
    location = jumped.headers["location"]
    parsed = urlparse(location)
    callback = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    finished = api.anonymous.get(callback, headers=headers, follow_redirects=False)
    assert finished.status_code == 200, finished.text
    return headers, integration_id


def _wait_run(api: KeyApi, integration_id: str, *, status: str, timeout: float = WAIT_SECONDS) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: list[dict[str, Any]] = []
    while time.time() < deadline:
        last = _runs(api, integration_id)
        match = [row for row in last if row["status"] == status]
        if match:
            return match[-1]
        time.sleep(0.1)
    raise AssertionError(f"wanted a {status} run; last={last}")


def _runs(api: KeyApi, integration_id: str) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url) as connection:
        rows = connection.execute(
            """
            SELECT id, status, records_added, error
            FROM sync_runs
            WHERE integration_id = %s
            ORDER BY created_at, attempt
            """,
            (integration_id,),
        ).fetchall()
    return [{"id": row[0], "status": row[1], "records_added": row[2], "error": row[3]} for row in rows]


def _records(api: KeyApi, integration_id: str, resource: str) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url) as connection:
        rows = connection.execute(
            """
            SELECT external_id, data, deleted_at
            FROM records
            WHERE integration_id = %s AND resource_type = %s
            ORDER BY external_id
            """,
            (integration_id, resource),
        ).fetchall()
    return [{"external_id": row[0], "data": row[1], "deleted_at": row[2]} for row in rows]


def _position(api: KeyApi, integration_id: str) -> dict[str, Any] | None:
    with psycopg.connect(api.database_url) as connection:
        row = connection.execute(
            """
            SELECT position FROM sync_state
            WHERE integration_id = %s AND resource = %s
            """,
            (integration_id, "gmail.message"),
        ).fetchone()
    return None if row is None else row[0]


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


def test_filters(api: KeyApi, google: Any) -> None:
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    google.mailbox = [
        make_message(
            "m-keep",
            thread_id="thr-keep",
            subject="Keep this",
            sender="ada@example.com",
            to="alan@example.com",
            labels=["INBOX"],
            when=now,
            unread=True,
            attachment=True,
        ),
        make_message(
            "m-other",
            thread_id="thr-other",
            subject="Other mail",
            sender="grace@example.com",
            to="ops@example.com",
            labels=["SENT"],
            when=now - timedelta(days=2),
            unread=False,
            attachment=False,
        ),
    ]
    google.history_id = "4242"
    headers, integration_id = _connect(api, google, {"backfill": "last_messages", "backfill_count": 10})
    _wait_run(api, integration_id, status="succeeded")

    cases = {
        "threadId": ("threadId", "thr-keep"),
        "from": ("from[contains]", "ada@example.com"),
        "to": ("to[contains]", "alan@example.com"),
        "subject": ("subject[contains]", "Keep this"),
        "date": ("date", "2026-12-20T12:00:00Z"),
        "labelIds": ("labelIds[contains]", "INBOX"),
        "isUnread": ("isUnread", "true"),
        "hasAttachments": ("hasAttachments", "true"),
    }
    matched = 0
    for _name, (key, value) in cases.items():
        response = api.anonymous.get(
            f"/api/integrations/{integration_id}/records/gmail.message",
            params={key: value},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        ids = [item["external_id"] for item in response.json()["items"]]
        assert ids == ["m-keep"], (key, ids)
        matched += 1
    assert matched == 8

    search = api.anonymous.get(
        f"/api/integrations/{integration_id}/records/gmail.message",
        params={"q": "Keep"},
        headers=headers,
    )
    assert search.status_code == 200, search.text
    assert [item["external_id"] for item in search.json()["items"]] == ["m-keep"]


def test_limits(api: KeyApi, google: Any) -> None:
    today = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    mailbox: list[dict[str, Any]] = []
    for index in range(500):
        labels = ["INBOX"]
        if index < 10:
            labels = ["SPAM"]
        elif index < 20:
            labels = ["TRASH"]
        when = today - timedelta(days=index % 40)
        mailbox.append(
            make_message(
                f"m-{index:03d}",
                subject=f"Mail {index}",
                labels=labels,
                when=when,
                unread=index % 2 == 0,
            )
        )
    google.mailbox = mailbox
    google.history_id = "7777"
    headers, integration_id = _connect(
        api,
        google,
        {"backfill": "last_messages", "backfill_count": 25},
    )
    _wait_run(api, integration_id, status="succeeded")

    stored = [row for row in _records(api, integration_id, "gmail.message") if row["deleted_at"] is None]
    assert len(stored) == 25
    spam_or_trash = [
        row
        for row in stored
        if set(row["data"].get("labelIds") or []) & {"SPAM", "TRASH"}
    ]
    assert spam_or_trash == []
    threads = [row for row in _records(api, integration_id, "gmail.thread") if row["deleted_at"] is None]
    stored_labels = [row for row in _records(api, integration_id, "gmail.label") if row["deleted_at"] is None]
    assert len(threads) == 25
    assert {row["external_id"] for row in stored_labels} >= {"INBOX"}
    position = _position(api, integration_id)
    assert position is not None
    assert position["history_id"] == "7777"
    assert position["complete"] is True

    listed = api.anonymous.get(
        f"/api/integrations/{integration_id}/records/gmail.message",
        headers=headers,
    )
    assert listed.status_code == 200, listed.text


def test_resume(api: KeyApi, google: Any) -> None:
    today = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    google.mailbox = [
        make_message(f"m-{index:03d}", subject=f"Resume {index}", when=today - timedelta(minutes=index))
        for index in range(120)
    ]
    google.history_id = "8888"
    google.fail_gets_after = 50
    headers, integration_id = _connect(
        api,
        google,
        {"backfill": "last_messages", "backfill_count": 120},
    )
    failed = _wait_run(api, integration_id, status="failed")
    assert failed["error"]
    position = _position(api, integration_id)
    assert position is not None
    assert position["done"] == 50
    assert position["total"] == 120
    stored_halfway = [row for row in _records(api, integration_id, "gmail.message") if row["deleted_at"] is None]
    assert len(stored_halfway) == 50

    runs = api.anonymous.get(f"/api/integrations/{integration_id}/sync-runs", headers=headers)
    assert runs.status_code == 200, runs.text
    progress = runs.json()["items"][0]
    assert progress["progress_done"] == 50
    assert progress["progress_total"] == 120

    google.fail_gets_after = None
    from app.jobs.worker import start_worker, stop_worker

    stop_worker()
    start_worker()
    deadline = time.time() + 30
    succeeded = None
    while time.time() < deadline:
        _run_due_jobs_now(api, integration_id)
        runs = _runs(api, integration_id)
        match = [row for row in runs if row["status"] == "succeeded"]
        if match:
            succeeded = match[-1]
            break
        time.sleep(0.2)
    assert succeeded is not None, _runs(api, integration_id)
    stored = [row for row in _records(api, integration_id, "gmail.message") if row["deleted_at"] is None]
    ids = [row["external_id"] for row in stored]
    assert len(ids) == 120
    assert len(set(ids)) == 120
    finished = _position(api, integration_id)
    assert finished is not None
    assert finished["history_id"] == "8888"
    assert finished["done"] == 120
    assert finished["total"] == 120
