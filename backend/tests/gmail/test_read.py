from __future__ import annotations

import gc
import hashlib
import os
import threading
import time
import tracemalloc
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer
from mcp_client import call as mcp_call

from conftest import admin_environ, free_port, reset_database, wait_for_http
from gmail.test_backfill import make_message

OAUTH_SETTINGS = {
    "client_id": "gmail-client-uc69",
    "client_secret": "gmail-client-secret-uc69",
}
EMAIL = "read.user@gmail.com"
WAIT_SECONDS = 20.0
ATTACHMENT_BYTES = 20 * 1024 * 1024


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


def _read(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read",)))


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


def _wait_backfill(api: KeyApi, integration_id: str, headers: dict[str, str]) -> None:
    deadline = time.time() + WAIT_SECONDS
    last: list[dict[str, Any]] = []
    while time.time() < deadline:
        response = api.anonymous.get(
            f"/api/integrations/{integration_id}/sync-runs",
            headers=headers,
        )
        if response.status_code == 200:
            last = response.json()["items"]
            if any(row["status"] == "succeeded" and row["job_type"] == "gmail.backfill" for row in last):
                return
        time.sleep(0.1)
    raise AssertionError(f"wanted a succeeded backfill; last={last}")


def _synced(api: KeyApi, google: Any, mailbox: list[dict[str, Any]], labels: list[dict[str, Any]] | None = None) -> str:
    google.mailbox = mailbox
    google.history_id = "4242"
    if labels is not None:
        google.labels = labels
    headers, integration_id = _connect(api, google, {"backfill": "last_messages", "backfill_count": 50})
    _wait_backfill(api, integration_id, headers)
    return integration_id


def _ids(payload: dict[str, Any]) -> list[str]:
    return [str(item["id"]) for item in payload["items"]]


def test_endpoints(api: KeyApi, google: Any) -> None:
    when = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    mailbox = [
        make_message(
            "m-keep",
            thread_id="thr-keep",
            subject="Keep this",
            sender="ada@example.com",
            to="alan@example.com",
            labels=["INBOX"],
            when=when,
            unread=True,
            attachment=True,
            body="Please read the invoice",
        )
    ]
    integration_id = _synced(api, google, mailbox)
    headers = _read(api)
    base = f"/gmail-integration/{integration_id}"

    profile = api.anonymous.get(f"{base}/profile", headers=headers)
    assert profile.status_code == 200, profile.text
    assert profile.json()["emailAddress"] == EMAIL
    assert profile.json()["historyId"] == "4242"

    messages = api.anonymous.get(f"{base}/messages", headers=headers)
    assert messages.status_code == 200, messages.text
    assert _ids(messages.json()) == ["m-keep"]
    assert messages.json()["items"][0]["subject"] == "Keep this"

    one = api.anonymous.get(f"{base}/messages/m-keep", headers=headers)
    assert one.status_code == 200, one.text
    assert one.json()["id"] == "m-keep"
    assert one.json()["textBody"] == "Please read the invoice"

    live = api.anonymous.get(f"{base}/messages/m-keep", params={"live": "true"}, headers=headers)
    assert live.status_code == 200, live.text
    assert live.json()["id"] == "m-keep"

    raw = api.anonymous.get(f"{base}/messages/m-keep/raw", headers=headers)
    assert raw.status_code == 200, raw.text
    assert b"Subject: Keep this" in raw.content
    assert b"Please read the invoice" in raw.content

    attachment = api.anonymous.get(f"{base}/messages/m-keep/attachments/att-m-keep", headers=headers)
    assert attachment.status_code == 200, attachment.text
    assert attachment.headers["content-type"].startswith("application/octet-stream")
    assert "attachment" in attachment.headers["content-disposition"]
    assert attachment.headers["x-content-type-options"] == "nosniff"
    assert len(attachment.content) == 32

    threads = api.anonymous.get(f"{base}/threads", headers=headers)
    assert threads.status_code == 200, threads.text
    assert _ids(threads.json()) == ["thr-keep"]

    thread = api.anonymous.get(f"{base}/threads/thr-keep", headers=headers)
    assert thread.status_code == 200, thread.text
    assert thread.json()["id"] == "thr-keep"
    assert [item["id"] for item in thread.json()["messages"]] == ["m-keep"]

    labels = api.anonymous.get(f"{base}/labels", headers=headers)
    assert labels.status_code == 200, labels.text
    assert "INBOX" in _ids(labels.json())

    search = api.anonymous.get(f"{base}/search", params={"q": "invoice"}, headers=headers)
    assert search.status_code == 200, search.text
    assert _ids(search.json()) == ["m-keep"]


def test_filters(api: KeyApi, google: Any) -> None:
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    mailbox = [
        make_message(
            "m-keep",
            thread_id="thr-keep",
            subject="Keep this",
            sender="ada@example.com",
            to="alan@example.com",
            labels=["INBOX", "Label_work"],
            when=now,
            unread=True,
            attachment=True,
            body="Keep this body",
        ),
        make_message(
            "m-keep-2",
            thread_id="thr-keep-2",
            subject="Keep this too",
            sender="ada@example.com",
            to="alan@example.com",
            labels=["INBOX", "Label_work"],
            when=now - timedelta(hours=1),
            unread=True,
            attachment=True,
            body="Keep this body too",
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
            body="Other body",
        ),
    ]
    labels = [
        {"id": "INBOX", "name": "INBOX", "type": "system", "messagesTotal": 2, "messagesUnread": 2},
        {"id": "UNREAD", "name": "UNREAD", "type": "system", "messagesTotal": 2, "messagesUnread": 2},
        {"id": "SENT", "name": "SENT", "type": "system", "messagesTotal": 1, "messagesUnread": 0},
        {"id": "Label_work", "name": "Work", "type": "user", "messagesTotal": 2, "messagesUnread": 2},
    ]
    integration_id = _synced(api, google, mailbox, labels)
    headers = _read(api)
    path = f"/gmail-integration/{integration_id}/messages"

    cases = {
        "from": {"from": "ada@example.com"},
        "to": {"to": "alan@example.com"},
        "subject": {"subject": "Keep this"},
        "label": {"label": "Work"},
        "unread": {"unread": "true"},
        "has_attachment": {"has_attachment": "true"},
        "thread_id": {"thread_id": "thr-keep"},
        "after": {"after": "2026-12-20T00:00:00Z"},
        "before": {"before": "2026-12-20T23:59:59Z"},
        "q": {"q": "Keep"},
    }
    expected = {
        "from": ["m-keep", "m-keep-2"],
        "to": ["m-keep", "m-keep-2"],
        "subject": ["m-keep", "m-keep-2"],
        "label": ["m-keep", "m-keep-2"],
        "unread": ["m-keep", "m-keep-2"],
        "has_attachment": ["m-keep", "m-keep-2"],
        "thread_id": ["m-keep"],
        "after": ["m-keep", "m-keep-2"],
        "before": ["m-keep", "m-keep-2", "m-other"],
        "q": ["m-keep", "m-keep-2"],
    }
    matched = 0
    for name, params in cases.items():
        response = api.anonymous.get(path, params=params, headers=headers)
        assert response.status_code == 200, (name, response.text)
        ids = _ids(response.json())
        assert sorted(ids) == sorted(expected[name]), (name, ids)
        matched += 1
    assert matched == 10

    mixed = api.anonymous.get(
        path,
        params={"from": "ada@example.com", "unread": "true", "label": "Label_work", "q": "Keep"},
        headers=headers,
    )
    assert mixed.status_code == 200, mixed.text
    assert sorted(_ids(mixed.json())) == ["m-keep", "m-keep-2"]

    first = api.anonymous.get(path, params={"from": "ada@example.com", "limit": 1}, headers=headers)
    assert first.status_code == 200, first.text
    assert len(first.json()["items"]) == 1
    cursor = first.json()["next_cursor"]
    assert cursor
    second = api.anonymous.get(
        path,
        params={"from": "ada@example.com", "limit": 1, "cursor": cursor},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    assert len(second.json()["items"]) == 1
    assert _ids(first.json())[0] != _ids(second.json())[0]
    assert sorted(_ids(first.json()) + _ids(second.json())) == ["m-keep", "m-keep-2"]


def _attachment_digest(size: int) -> str:
    digest = hashlib.sha256()
    written = 0
    chunk = 64 * 1024
    while written < size:
        take = min(chunk, size - written)
        digest.update(bytes((written + offset) % 256 for offset in range(take)))
        written += take
    return digest.hexdigest()


def test_attachment(api: KeyApi, google: Any) -> None:
    mailbox = [
        make_message(
            "m-big",
            thread_id="thr-big",
            subject="Big file",
            attachment=True,
            body="See attached",
        )
    ]
    google.attachment_sizes[("m-big", "att-m-big")] = ATTACHMENT_BYTES
    integration_id = _synced(api, google, mailbox)
    headers = _read(api)
    url = f"/gmail-integration/{integration_id}/messages/m-big/attachments/att-m-big"

    from app.main import app

    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for_http(f"http://127.0.0.1:{port}/openapi.json")
    try:
        gc.collect()
        tracemalloc.start()
        before = tracemalloc.get_traced_memory()[0]
        digest = hashlib.sha256()
        received = 0
        with httpx.stream("GET", f"http://127.0.0.1:{port}{url}", headers=headers, timeout=30.0) as response:
            assert response.status_code == 200, response.read()
            assert "attachment" in response.headers["content-disposition"]
            assert response.headers["x-content-type-options"] == "nosniff"
            for chunk in response.iter_bytes(64 * 1024):
                digest.update(chunk)
                received += len(chunk)
        _current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    assert received == ATTACHMENT_BYTES
    assert digest.hexdigest() == _attachment_digest(ATTACHMENT_BYTES)
    growth = peak - before
    assert growth < 5 * 1024 * 1024, f"memory grew by {growth} bytes"


def test_missing_attachment(api: KeyApi, google: Any) -> None:
    mailbox = [
        make_message(
            "m-keep",
            thread_id="thr-keep",
            subject="Keep this",
            attachment=True,
            body="See attached",
        )
    ]
    integration_id = _synced(api, google, mailbox)
    headers = _read(api)
    url = f"/gmail-integration/{integration_id}/messages/m-keep/attachments/no-such"

    from app.main import app

    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for_http(f"http://127.0.0.1:{port}/openapi.json")
    try:
        response = httpx.get(f"http://127.0.0.1:{port}{url}", headers=headers, timeout=10.0)
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


def test_mcp_client_finds_a_message(api: KeyApi, google: Any) -> None:
    integration_id = _synced(
        api,
        google,
        [
            make_message("m-1", subject="Lunch", body="See you at noon", unread=True),
            make_message("m-2", subject="Invoice 42", body="Please pay", sender="bills@example.com"),
        ],
    )
    key = api.create_key()
    [integration] = mcp_call(api, key, "list_integrations")["items"]
    assert (integration["id"], integration["connector_slug"]) == (integration_id, "gmail")

    query = {"integration_id": integration_id, "resource_type": "gmail.message"}
    found = mcp_call(api, key, "query_records", **query, q="invoice", fields=["subject", "from"])
    assert [item["external_id"] for item in found["items"]] == ["m-2"]
    unread = mcp_call(api, key, "query_records", **query, filters=[{"field": "isUnread", "value": True}])
    assert [item["external_id"] for item in unread["items"]] == ["m-1"]
    message = mcp_call(api, key, "read_record", **query, external_id="m-2")
    assert message["data"]["subject"] == "Invoice 42"
