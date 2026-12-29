from __future__ import annotations

import base64
import os
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import admin_environ, reset_database
from gmail.test_backfill import make_message

OAUTH_SETTINGS = {
    "client_id": "gmail-client-uc70",
    "client_secret": "gmail-client-secret-uc70",
}
EMAIL = "write.user@gmail.com"
WAIT_SECONDS = 20.0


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


def _write(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read", "write")))


def _read(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read",)))


def _connect(
    api: KeyApi,
    google: Any,
    settings: dict[str, Any] | None = None,
) -> tuple[dict[str, str], str]:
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


def _ready(
    api: KeyApi,
    google: Any,
    mailbox: list[dict[str, Any]] | None = None,
    *,
    access: str = "read_write",
) -> tuple[str, dict[str, str]]:
    google.mailbox = list(mailbox or [])
    google.history_id = "4242"
    google.labels = [
        {"id": "INBOX", "name": "INBOX", "type": "system", "messagesTotal": 1, "messagesUnread": 1},
        {"id": "UNREAD", "name": "UNREAD", "type": "system", "messagesTotal": 1, "messagesUnread": 1},
        {"id": "SENT", "name": "SENT", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
        {"id": "STARRED", "name": "STARRED", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
        {"id": "TRASH", "name": "TRASH", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
        {"id": "DRAFT", "name": "DRAFT", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
    ]
    headers, integration_id = _connect(
        api,
        google,
        {"access": access, "backfill": "last_messages", "backfill_count": 50},
    )
    _wait_backfill(api, integration_id, headers)
    return integration_id, _write(api)


def _original() -> dict[str, Any]:
    message = make_message(
        "m-keep",
        thread_id="thr-keep",
        subject="Notes",
        sender="Ada Lovelace <ada@example.com>",
        to=f"Write User <{EMAIL}>, Alan Turing <alan@example.com>",
        labels=["INBOX", "UNREAD"],
        when=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
        unread=True,
        body="Please read",
    )
    headers = message["payload"]["headers"]
    headers.append({"name": "Cc", "value": "Alan Turing <alan@example.com>, Grace Hopper <grace@example.com>"})
    headers.append({"name": "Message-ID", "value": "<orig-1@example.com>"})
    headers.append({"name": "References", "value": "<earlier@example.com>"})
    return message


def test_endpoints(api: KeyApi, google: Any) -> None:
    integration_id, headers = _ready(api, google, [_original()])
    base = f"/gmail-integration/{integration_id}"
    seen = 0

    sent = api.anonymous.post(
        f"{base}/messages/send",
        json={
            "to": ["alan@example.com"],
            "cc": ["grace@example.com"],
            "bcc": ["hidden@example.com"],
            "subject": "こんにちは",
            "text": "本文",
            "html": "<p>本文</p>",
            "reply_to": EMAIL,
            "headers": {"X-Campaign": "spring"},
            "attachments": [
                {
                    "filename": "notes.txt",
                    "mime_type": "text/plain",
                    "content": base64.b64encode(b"hello file").decode("ascii"),
                }
            ],
        },
        headers=headers,
    )
    assert sent.status_code == 200, sent.text
    sent_id = sent.json()["id"]
    stored = api.anonymous.get(f"{base}/messages/{sent_id}", headers=headers)
    assert stored.status_code == 200, stored.text
    assert stored.json()["subject"] == "こんにちは"
    seen += 1

    reply = api.anonymous.post(f"{base}/messages/m-keep/reply", json={"text": "Thanks."}, headers=headers)
    assert reply.status_code == 200, reply.text
    assert reply.json()["threadId"] == "thr-keep"
    seen += 1

    reply_all = api.anonymous.post(f"{base}/messages/m-keep/reply-all", json={"text": "Thanks all."}, headers=headers)
    assert reply_all.status_code == 200, reply_all.text
    assert reply_all.json()["threadId"] == "thr-keep"
    seen += 1

    forwarded = api.anonymous.post(
        f"{base}/messages/m-keep/forward",
        json={"to": ["ops@example.com"], "text": "FYI"},
        headers=headers,
    )
    assert forwarded.status_code == 200, forwarded.text
    assert forwarded.json()["threadId"] == "thr-keep"
    seen += 1

    created = api.anonymous.post(
        f"{base}/drafts",
        json={"to": ["alan@example.com"], "subject": "Draft", "text": "Later"},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    draft_id = created.json()["id"]
    draft_message_id = created.json()["message"]["id"]
    stored_draft = api.anonymous.get(f"{base}/messages/{draft_message_id}", headers=headers)
    assert stored_draft.status_code == 200, stored_draft.text
    seen += 1

    listed = api.anonymous.get(f"{base}/drafts", headers=headers)
    assert listed.status_code == 200, listed.text
    assert any(item["id"] == draft_id for item in listed.json()["items"])
    seen += 1

    updated = api.anonymous.patch(
        f"{base}/drafts/{draft_id}",
        json={"to": ["alan@example.com"], "subject": "Draft 2", "text": "Soon"},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    updated_id = updated.json()["message"]["id"]
    assert api.anonymous.get(f"{base}/messages/{updated_id}", headers=headers).json()["subject"] == "Draft 2"
    # Gmail gave the draft message a new id, so the old one must not stay in the store.
    assert api.anonymous.get(f"{base}/messages/{draft_message_id}", headers=headers).status_code == 404
    seen += 1

    extra = api.anonymous.post(
        f"{base}/drafts",
        json={"to": ["alan@example.com"], "subject": "Gone", "text": "Delete me"},
        headers=headers,
    )
    assert extra.status_code == 200, extra.text
    deleted = api.anonymous.delete(f"{base}/drafts/{extra.json()['id']}", headers=headers)
    assert deleted.status_code == 200, deleted.text
    seen += 1

    sent_draft = api.anonymous.post(f"{base}/drafts/{draft_id}/send", headers=headers)
    assert sent_draft.status_code == 200, sent_draft.text
    stored_sent = api.anonymous.get(f"{base}/messages/{sent_draft.json()['id']}", headers=headers)
    assert stored_sent.status_code == 200, stored_sent.text
    assert stored_sent.json()["labelIds"] == ["SENT"]
    assert api.anonymous.get(f"{base}/messages/{updated_id}", headers=headers).status_code == 404
    seen += 1

    modified = api.anonymous.post(
        f"{base}/messages/m-keep/modify",
        json={"add_label_ids": ["STARRED"], "remove_label_ids": []},
        headers=headers,
    )
    assert modified.status_code == 200, modified.text
    assert "STARRED" in modified.json()["labelIds"]
    stored_mod = api.anonymous.get(f"{base}/messages/m-keep", headers=headers)
    assert "STARRED" in stored_mod.json()["labelIds"]
    seen += 1

    read = api.anonymous.post(f"{base}/messages/m-keep/mark-read", headers=headers)
    assert read.status_code == 200, read.text
    assert "UNREAD" not in read.json()["labelIds"]
    seen += 1

    unread = api.anonymous.post(f"{base}/messages/m-keep/mark-unread", headers=headers)
    assert unread.status_code == 200, unread.text
    assert "UNREAD" in unread.json()["labelIds"]
    seen += 1

    archived = api.anonymous.post(f"{base}/messages/m-keep/archive", headers=headers)
    assert archived.status_code == 200, archived.text
    assert "INBOX" not in archived.json()["labelIds"]
    seen += 1

    starred = api.anonymous.post(f"{base}/messages/m-keep/star", headers=headers)
    assert starred.status_code == 200, starred.text
    seen += 1

    unstarred = api.anonymous.post(f"{base}/messages/m-keep/unstar", headers=headers)
    assert unstarred.status_code == 200, unstarred.text
    assert "STARRED" not in unstarred.json()["labelIds"]
    seen += 1

    trashed = api.anonymous.post(f"{base}/messages/m-keep/trash", headers=headers)
    assert trashed.status_code == 200, trashed.text
    assert "TRASH" in trashed.json()["labelIds"]
    stored_trash = api.anonymous.get(f"{base}/messages/m-keep", headers=headers)
    assert "TRASH" in stored_trash.json()["labelIds"]
    seen += 1

    restored = api.anonymous.post(f"{base}/messages/m-keep/untrash", headers=headers)
    assert restored.status_code == 200, restored.text
    assert "TRASH" not in restored.json()["labelIds"]
    seen += 1

    label = api.anonymous.post(f"{base}/labels", json={"name": "Follow up"}, headers=headers)
    assert label.status_code == 200, label.text
    label_id = label.json()["id"]
    labels = api.anonymous.get(f"{base}/labels", headers=headers)
    assert any(item["id"] == label_id for item in labels.json()["items"])
    seen += 1

    renamed = api.anonymous.patch(f"{base}/labels/{label_id}", json={"name": "Waiting"}, headers=headers)
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Waiting"
    seen += 1

    removed = api.anonymous.delete(f"{base}/labels/{label_id}", headers=headers)
    assert removed.status_code == 200, removed.text
    labels_after = api.anonymous.get(f"{base}/labels", headers=headers)
    assert all(item["id"] != label_id for item in labels_after.json()["items"])
    seen += 1

    assert seen == 20


def test_send_once(api: KeyApi, google: Any) -> None:
    integration_id, headers = _ready(api, google, [])
    path = f"/gmail-integration/{integration_id}/messages/send"
    body = {"to": ["alan@example.com"], "subject": "Once", "text": "Hello"}
    keyed = {**headers, "Idempotency-Key": "send-once-1"}
    first = api.anonymous.post(path, json=body, headers=keyed)
    second = api.anonymous.post(path, json=body, headers=keyed)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json() == second.json()
    assert google.send_count == 1


def test_refused(api: KeyApi, google: Any) -> None:
    integration_id, _write_headers = _ready(api, google, [_original()])
    before = len(google.gmail_calls)
    refused = api.anonymous.post(
        f"/gmail-integration/{integration_id}/messages/send",
        json={"to": ["alan@example.com"], "subject": "No", "text": "No"},
        headers=_read(api),
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "scope_missing"
    assert len(google.gmail_calls) == before

    read_only_id, write_headers = _ready(api, google, [_original()], access="read_only")
    before_ro = len(google.gmail_calls)
    blocked = api.anonymous.post(
        f"/gmail-integration/{read_only_id}/messages/send",
        json={"to": ["alan@example.com"], "subject": "No", "text": "No"},
        headers=write_headers,
    )
    assert blocked.status_code == 403, blocked.text
    assert blocked.json()["error"]["code"] == "provider_scope_missing"
    assert len(google.gmail_calls) == before_ro


def test_send_once_when_the_store_step_fails(api: KeyApi, google: Any) -> None:
    """The email is out, so a failure after it must not make the caller send again."""

    integration_id, headers = _ready(api, google, [])
    base = f"/gmail-integration/{integration_id}"
    google.fail_gets_after = google.get_count
    body = {"to": ["alan@example.com"], "subject": "Once", "text": "Hello"}
    keyed = {**headers, "Idempotency-Key": "send-once-2"}
    first = api.anonymous.post(f"{base}/messages/send", json=body, headers=keyed)
    second = api.anonymous.post(f"{base}/messages/send", json=body, headers=keyed)
    assert first.status_code == 200, first.text
    assert first.json() == second.json()
    assert google.send_count == 1
    stored = api.anonymous.get(f"{base}/messages/{first.json()['id']}", headers=headers).json()
    assert (stored["subject"], stored["textBody"].strip(), stored["labelIds"]) == ("Once", "Hello", ["SENT"])


def test_rate_limited_send_can_retry_with_the_same_key(api: KeyApi, google: Any) -> None:
    integration_id, headers = _ready(api, google, [])
    path = f"/gmail-integration/{integration_id}/messages/send"
    google.gmail_error = {
        "status": 429,
        "error": {
            "code": 429,
            "message": "Too many requests",
            "errors": [{"reason": "rateLimitExceeded", "message": "Rate Limit Exceeded"}],
        },
    }
    keyed = {**headers, "Idempotency-Key": "rate-1"}
    body = {"to": ["alan@example.com"], "text": "Hello"}
    limited = api.anonymous.post(path, json=body, headers=keyed)
    assert limited.status_code == 429, limited.text
    assert limited.json()["error"]["code"] == "rate_limited"
    assert google.send_count == 0

    google.gmail_error = None
    retry = api.anonymous.post(path, json=body, headers=keyed)
    assert retry.status_code == 200, retry.text
    assert google.send_count == 1


def test_unclear_send_is_not_repeated(api: KeyApi, google: Any) -> None:
    integration_id, headers = _ready(api, google, [])
    path = f"/gmail-integration/{integration_id}/messages/send"
    google.gmail_error = {
        "status": 503,
        "error": {"code": 503, "message": "Backend", "errors": [{"reason": "rateLimitExceeded"}]},
    }
    before = len(google.gmail_calls)
    keyed = {**headers, "Idempotency-Key": "unclear-1"}
    body = {"to": ["alan@example.com"], "text": "Hello"}
    for _ in range(2):
        answer = api.anonymous.post(path, json=body, headers=keyed)
        assert answer.status_code == 409, answer.text
        assert "Sent" in answer.json()["error"]["hint"]
    assert len(google.gmail_calls) == before + 1


def test_large_message(api: KeyApi, google: Any) -> None:
    integration_id, headers = _ready(api, google, [])
    base = f"/gmail-integration/{integration_id}"
    data = bytes(range(256)) * 4096 * 8
    file = {"filename": "big.bin", "content": base64.b64encode(data).decode("ascii")}
    body = {"to": ["alan@example.com"], "subject": "Big", "text": "Hello", "attachments": [file]}
    sent = api.anonymous.post(f"{base}/messages/send", json=body, headers=headers)
    assert sent.status_code == 200, sent.text
    assert sent.json()["attachments"][0]["size"] == len(data)
    draft = api.anonymous.post(f"{base}/drafts", json=body, headers=headers)
    assert draft.status_code == 200, draft.text
    assert google.upload_count == 2


def test_forward_carries_text_and_files(api: KeyApi, google: Any) -> None:
    original = make_message("m-file", subject="Report", body="The numbers", attachment=True)
    integration_id, headers = _ready(api, google, [original])
    sent = api.anonymous.post(
        f"/gmail-integration/{integration_id}/messages/m-file/forward",
        json={"to": ["ops@example.com"], "text": "FYI"},
        headers=headers,
    )
    assert sent.status_code == 200, sent.text
    assert "FYI" in sent.json()["textBody"] and "The numbers" in sent.json()["textBody"]
    assert [(item["filename"], item["size"]) for item in sent.json()["attachments"]] == [("file.pdf", 32)]


def test_draft_update_stays_in_thread(api: KeyApi, google: Any) -> None:
    integration_id, headers = _ready(api, google, [_original()])
    base = f"/gmail-integration/{integration_id}"
    fields = {"to": ["ada@example.com"], "subject": "Re: Notes", "text": "One"}
    reply_headers = {"In-Reply-To": "<orig-1@example.com>", "References": "<orig-1@example.com>"}
    created = api.anonymous.post(f"{base}/drafts", json={**fields, "headers": reply_headers}, headers=headers)
    assert created.status_code == 200, created.text
    updated = api.anonymous.patch(
        f"{base}/drafts/{created.json()['id']}", json={**fields, "text": "Two"}, headers=headers
    )
    assert updated.status_code == 200, updated.text
    message = updated.json()["message"]
    assert message["threadId"] == created.json()["message"]["threadId"]
    assert message["headers"]["In-Reply-To"] == "<orig-1@example.com>"
    thread = api.anonymous.get(f"{base}/threads/{message['threadId']}", headers=headers).json()
    assert thread["messageIds"] == [message["id"]]
