from __future__ import annotations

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
from gmail.test_backfill import make_message

OAUTH_SETTINGS = {
    "client_id": "gmail-client-uc65",
    "client_secret": "gmail-client-secret-uc65",
}
EMAIL = "sync.user@gmail.com"
WAIT_SECONDS = 20.0
SPAM_TRASH = {"SPAM", "TRASH"}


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


def _wait_backfill(api: KeyApi, integration_id: str) -> None:
    deadline = time.time() + WAIT_SECONDS
    last: list[dict[str, Any]] = []
    while time.time() < deadline:
        last = _runs(api, integration_id)
        if any(row["status"] == "succeeded" and row["job_type"] == "gmail.backfill" for row in last):
            return
        time.sleep(0.1)
    raise AssertionError(f"wanted a succeeded backfill; last={last}")


def _runs(api: KeyApi, integration_id: str) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url) as connection:
        rows = connection.execute(
            """
            SELECT id, job_type, status, records_added, error
            FROM sync_runs
            WHERE integration_id = %s
            ORDER BY created_at, attempt
            """,
            (integration_id,),
        ).fetchall()
    return [
        {"id": row[0], "job_type": row[1], "status": row[2], "records_added": row[3], "error": row[4]}
        for row in rows
    ]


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


def _sync_now(api: KeyApi, headers: dict[str, str], integration_id: str) -> str:
    started = api.anonymous.post(
        f"/api/integrations/{integration_id}/sync",
        json={"resource": "gmail.message", "mode": "incremental"},
        headers=headers,
    )
    assert started.status_code == 202, started.text
    run_id = str(started.json()["run_id"])
    deadline = time.time() + WAIT_SECONDS
    last: tuple[Any, ...] | None = None
    while time.time() < deadline:
        with psycopg.connect(api.database_url) as connection:
            last = connection.execute(
                "SELECT status, error FROM sync_runs WHERE id = %s",
                (run_id,),
            ).fetchone()
        if last and last[0] == "succeeded":
            return run_id
        if last and last[0] == "failed":
            raise AssertionError(f"incremental sync failed: {last[1]}")
        time.sleep(0.1)
    raise AssertionError(f"wanted succeeded incremental run {run_id}; last={last}")


def _subject(message: dict[str, Any]) -> str:
    raw = message.get("payload")
    payload = raw if isinstance(raw, dict) else {}
    for header in payload.get("headers") or []:
        if isinstance(header, dict) and header.get("name") == "Subject":
            return str(header.get("value") or "")
    return ""


def _in_scope(message: dict[str, Any]) -> bool:
    labels = {str(item) for item in (message.get("labelIds") or [])}
    return labels.isdisjoint(SPAM_TRASH)


def mailbox_differences(api: KeyApi, integration_id: str, mailbox: list[dict[str, Any]]) -> list[str]:
    expected = {str(item["id"]): item for item in mailbox if item.get("id") and _in_scope(item)}
    stored = {
        row["external_id"]: row
        for row in _records(api, integration_id, "gmail.message")
        if row["deleted_at"] is None
    }
    diffs: list[str] = []
    for message_id, message in expected.items():
        row = stored.get(message_id)
        if row is None:
            diffs.append(f"missing message {message_id}")
            continue
        data = row["data"] if isinstance(row["data"], dict) else {}
        if sorted(str(item) for item in (data.get("labelIds") or [])) != sorted(
            str(item) for item in (message.get("labelIds") or [])
        ):
            diffs.append(f"labels {message_id}: {data.get('labelIds')} != {message.get('labelIds')}")
        if str(data.get("subject") or "") != _subject(message):
            diffs.append(f"subject {message_id}: {data.get('subject')!r} != {_subject(message)!r}")
        if bool(data.get("isUnread")) != ("UNREAD" in (message.get("labelIds") or [])):
            diffs.append(f"unread {message_id}")
    for message_id in stored:
        if message_id not in expected:
            diffs.append(f"extra message {message_id}")
    expected_threads = {str(item.get("threadId") or "") for item in expected.values() if item.get("threadId")}
    stored_threads = {
        row["external_id"]
        for row in _records(api, integration_id, "gmail.thread")
        if row["deleted_at"] is None
    }
    for thread_id in expected_threads:
        if thread_id not in stored_threads:
            diffs.append(f"missing thread {thread_id}")
    for thread_id in stored_threads:
        if thread_id not in expected_threads:
            diffs.append(f"extra thread {thread_id}")
    stored_labels = {
        row["external_id"]
        for row in _records(api, integration_id, "gmail.label")
        if row["deleted_at"] is None
    }
    expected_labels = {str(label) for item in mailbox for label in (item.get("labelIds") or [])}
    expected_labels.update({"INBOX", "UNREAD", "SPAM", "TRASH", "SENT"})
    for label_id in expected_labels:
        if label_id not in stored_labels:
            diffs.append(f"missing label {label_id}")
    return diffs


def _history_message(message: dict[str, Any]) -> dict[str, str]:
    return {"id": str(message["id"]), "threadId": str(message.get("threadId") or "")}


def _set_labels(google: Any, message_id: str, labels: list[str]) -> dict[str, Any]:
    mailbox = list(google.mailbox or [])
    found: dict[str, Any] | None = None
    for item in mailbox:
        if str(item.get("id")) == message_id:
            item["labelIds"] = list(labels)
            found = item
            break
    google.mailbox = mailbox
    assert found is not None
    return found


def test_changes(api: KeyApi, google: Any) -> None:
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    keep = make_message("m-keep", thread_id="thr-keep", subject="Keep this", labels=["INBOX"], when=now)
    gone = make_message("m-gone", thread_id="thr-gone", subject="Delete me", labels=["INBOX"], when=now)
    relabel = make_message(
        "m-relabel",
        thread_id="thr-relabel",
        subject="Relabel me",
        labels=["INBOX"],
        when=now,
        unread=True,
    )
    spam_move = make_message("m-spam", thread_id="thr-spam", subject="Move to spam", labels=["INBOX"], when=now)
    google.mailbox = [keep, gone, relabel, spam_move]
    google.history_id = "1000"
    google.history = []
    google.history_page_size = 1
    headers, integration_id = _connect(
        api,
        google,
        {"backfill": "last_messages", "backfill_count": 10},
    )
    _wait_backfill(api, integration_id)
    assert mailbox_differences(api, integration_id, list(google.mailbox or [])) == []

    added = make_message("m-new", thread_id="thr-new", subject="New mail", labels=["INBOX"], when=now)
    google.mailbox = [keep, relabel, spam_move, added]
    relabel = _set_labels(google, "m-relabel", ["INBOX"])
    spam_move = _set_labels(google, "m-spam", ["SPAM"])
    google.history = [
        {"id": "1001", "messagesAdded": [{"message": _history_message(added)}]},
        {"id": "1002", "messagesDeleted": [{"message": _history_message(gone)}]},
        {
            "id": "1003",
            "labelsRemoved": [{"message": _history_message(relabel), "labelIds": ["UNREAD"]}],
        },
        {
            "id": "1004",
            "labelsAdded": [{"message": _history_message(spam_move), "labelIds": ["SPAM"]}],
            "labelsRemoved": [{"message": _history_message(spam_move), "labelIds": ["INBOX"]}],
        },
        {"id": "1005", "messagesAdded": [{"message": {"id": "m-missing", "threadId": "thr-missing"}}]},
    ]
    google.history_id = "1005"
    _sync_now(api, headers, integration_id)

    diffs = mailbox_differences(api, integration_id, list(google.mailbox or []))
    assert diffs == [], diffs
    stored_gone = next(row for row in _records(api, integration_id, "gmail.message") if row["external_id"] == "m-gone")
    stored_spam = next(row for row in _records(api, integration_id, "gmail.message") if row["external_id"] == "m-spam")
    assert stored_gone["deleted_at"] is not None
    assert stored_spam["deleted_at"] is not None
    missing = [row for row in _records(api, integration_id, "gmail.message") if row["external_id"] == "m-missing"]
    assert missing == []
    position = _position(api, integration_id)
    assert position is not None
    assert position["history_id"] == "1005"

    spam_move = _set_labels(google, "m-spam", ["INBOX"])
    google.mailbox = [keep, relabel, spam_move, added]
    google.history = [
        {
            "id": "1006",
            "labelsRemoved": [{"message": _history_message(spam_move), "labelIds": ["SPAM"]}],
            "labelsAdded": [{"message": _history_message(spam_move), "labelIds": ["INBOX"]}],
        }
    ]
    google.history_id = "1006"
    _sync_now(api, headers, integration_id)
    diffs = mailbox_differences(api, integration_id, list(google.mailbox or []))
    assert diffs == [], diffs
    restored = next(row for row in _records(api, integration_id, "gmail.message") if row["external_id"] == "m-spam")
    assert restored["deleted_at"] is None
    position = _position(api, integration_id)
    assert position is not None
    assert position["history_id"] == "1006"


def test_too_old(api: KeyApi, google: Any) -> None:
    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    keep = make_message("m-keep", thread_id="thr-keep", subject="Still here", labels=["INBOX"], when=now)
    gone = make_message("m-gone", thread_id="thr-gone", subject="Will vanish", labels=["INBOX"], when=now)
    google.mailbox = [keep, gone]
    google.history_id = "2000"
    google.history = []
    headers, integration_id = _connect(
        api,
        google,
        {"backfill": "last_messages", "backfill_count": 10},
    )
    _wait_backfill(api, integration_id)
    before = _position(api, integration_id)
    assert before is not None
    assert before["history_id"] == "2000"

    added = make_message("m-new", thread_id="thr-new", subject="After expiry", labels=["INBOX"], when=now)
    google.mailbox = [keep, added]
    google.history = []
    google.history_too_old = True
    google.history_id = "3000"
    _sync_now(api, headers, integration_id)

    diffs = mailbox_differences(api, integration_id, list(google.mailbox or []))
    assert diffs == [], diffs
    stored_gone = next(row for row in _records(api, integration_id, "gmail.message") if row["external_id"] == "m-gone")
    assert stored_gone["deleted_at"] is not None
    position = _position(api, integration_id)
    assert position is not None
    assert position["history_id"] == "3000"
    assert position["history_id"] != before["history_id"]


def test_new_message_calls_a_webhook(api: KeyApi, google: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from fakes.webhook_receiver import FakeReceiver
    from test_webhooks import verify

    from app.settings import reset_settings_cache

    monkeypatch.setenv("ALLOW_PRIVATE_WEBHOOKS", "true")
    reset_settings_cache()
    receiver = FakeReceiver()
    try:
        now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        old = make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=now)
        google.mailbox = [old]
        google.history_id = "7000"
        google.history = []
        headers, integration_id = _connect(api, google, {"backfill": "last_messages", "backfill_count": 10})
        created = api.anonymous.post(
            f"/api/integrations/{integration_id}/webhooks",
            json={"url": receiver.url, "resource_types": ["gmail.message"], "events": ["record.added"]},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        _wait_backfill(api, integration_id)

        added = make_message("m-new", thread_id="thr-new", subject="New", labels=["INBOX"], when=now)
        google.mailbox = [old, added]
        google.history = [{"id": "7001", "messagesAdded": [{"message": _history_message(added)}]}]
        google.history_id = "7001"
        _sync_now(api, headers, integration_id)
        deadline = time.time() + WAIT_SECONDS
        while not receiver.messages and time.time() < deadline:
            time.sleep(0.05)

        # The history is too old, so the sync reads the whole mailbox again. That sends nothing.
        google.mailbox = [old, added, make_message("m-3", thread_id="thr-3", subject="3", labels=["INBOX"], when=now)]
        google.history = []
        google.history_too_old = True
        google.history_id = "8000"
        _sync_now(api, headers, integration_id)
        assert {row["external_id"] for row in _records(api, integration_id, "gmail.message")} >= {"m-3"}
        with psycopg.connect(api.database_url) as connection:
            events = connection.execute("SELECT external_id FROM webhook_deliveries").fetchall()
        assert events == [("m-new",)]

        assert [message["external_id"] for message in receiver.messages] == ["m-new"]
        assert receiver.messages[0]["resource_type"] == "gmail.message"
        assert "subject" not in str(receiver.messages[0]).lower()
        verify(created.json()["secret"], *receiver.requests[0])
    finally:
        receiver.stop()


def test_too_old_keeps_mail_still_in_the_mailbox(api: KeyApi, google: Any) -> None:
    older = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    newer = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    first = make_message("m1", thread_id="t1", subject="One", labels=["INBOX"], when=older)
    second = make_message("m2", thread_id="t2", subject="Two", labels=["INBOX"], when=older + timedelta(hours=1))
    google.mailbox = [first, second]
    google.history_id = "4000"
    google.history = []
    headers, integration_id = _connect(
        api,
        google,
        {"backfill": "last_messages", "backfill_count": 2},
    )
    _wait_backfill(api, integration_id)

    third = make_message("m3", thread_id="t3", subject="Three", labels=["INBOX"], when=newer)
    fourth = make_message("m4", thread_id="t4", subject="Four", labels=["INBOX"], when=newer + timedelta(hours=1))
    google.mailbox = [first, second, third, fourth]
    google.history = [
        {"id": "4001", "messagesAdded": [{"message": _history_message(third)}]},
        {"id": "4002", "messagesAdded": [{"message": _history_message(fourth)}]},
    ]
    google.history_id = "4002"
    _sync_now(api, headers, integration_id)
    assert mailbox_differences(api, integration_id, list(google.mailbox or [])) == []

    gone = first
    google.mailbox = [second, third, fourth]
    google.history = []
    google.history_too_old = True
    google.history_id = "5000"
    _sync_now(api, headers, integration_id)

    diffs = mailbox_differences(api, integration_id, list(google.mailbox or []))
    assert diffs == [], diffs
    stored_gone = next(row for row in _records(api, integration_id, "gmail.message") if row["external_id"] == gone["id"])
    assert stored_gone["deleted_at"] is not None
    live = {row["external_id"] for row in _records(api, integration_id, "gmail.message") if row["deleted_at"] is None}
    assert live == {"m2", "m3", "m4"}
    position = _position(api, integration_id)
    assert position is not None
    assert position["history_id"] == "5000"
