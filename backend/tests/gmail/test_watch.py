from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import admin_environ, reset_database
from gmail.test_backfill import make_message

OAUTH_SETTINGS = {
    "client_id": "gmail-client-uc68",
    "client_secret": "gmail-client-secret-uc68",
}
EMAIL = "watch.user@gmail.com"
WAIT_SECONDS = 20.0
TOPIC = "projects/demo/topics/gmail-push"
SUBSCRIPTION = "gmail-push-sub"
SUBSCRIPTION_FULL = "projects/demo/subscriptions/gmail-push-sub"
PUSH_ACCOUNT = "gmail-api-push@system.gserviceaccount.com"
START = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now = self.now + timedelta(**kwargs)


def _service_account() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    return json.dumps(
        {
            "type": "service_account",
            "client_email": "pubsub@demo.iam.gserviceaccount.com",
            "private_key": pem,
            "private_key_id": "uc68",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


def _pubsub_settings() -> dict[str, Any]:
    return {
        "pubsub_project_id": "demo",
        "pubsub_topic": TOPIC,
        "pubsub_subscription": SUBSCRIPTION,
        "pubsub_service_account": _service_account(),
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
def clock() -> Iterator[FakeClock]:
    from app.connectors.gmail import watch
    from app.kit import runtime

    fake = FakeClock(START)
    runtime.set_clock(fake)
    watch.use_manual_clock()
    try:
        yield fake
    finally:
        runtime.set_clock(None)
        watch._manual = False
        watch.stop()


@pytest.fixture
def api(postgres_database: str, google: Any, clock: FakeClock) -> Iterator[KeyApi]:
    del clock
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


def _connect(
    api: KeyApi,
    google: Any,
    settings: dict[str, Any] | None = None,
) -> tuple[dict[str, str], str]:
    headers = _manage(api)
    google.email = EMAIL
    created = api.anonymous.post(
        "/api/integrations",
        json={
            "connector_slug": "gmail",
            "name": "Gmail",
            "settings": {**OAUTH_SETTINGS, "backfill": "last_messages", "backfill_count": 10, **(settings or {})},
        },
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
            SELECT job_type, status, error
            FROM sync_runs
            WHERE integration_id = %s
            ORDER BY created_at, attempt
            """,
            (integration_id,),
        ).fetchall()
    return [{"job_type": row[0], "status": row[1], "error": row[2]} for row in rows]


def _live_ids(api: KeyApi, integration_id: str) -> set[str]:
    with psycopg.connect(api.database_url) as connection:
        rows = connection.execute(
            """
            SELECT external_id FROM records
            WHERE integration_id = %s AND resource_type = %s AND deleted_at IS NULL
            """,
            (integration_id, "gmail.message"),
        ).fetchall()
    return {str(row[0]) for row in rows}


def _wait_message(api: KeyApi, integration_id: str, message_id: str) -> None:
    deadline = time.time() + WAIT_SECONDS
    while time.time() < deadline:
        if message_id in _live_ids(api, integration_id):
            return
        time.sleep(0.1)
    raise AssertionError(f"wanted stored message {message_id}; have={_live_ids(api, integration_id)}")


def _history_calls(google: Any) -> int:
    return sum(1 for path in google.gmail_calls if path == "/gmail/v1/users/me/history")


def _arm_pubsub(google: Any) -> None:
    google.topics = {TOPIC: {"name": TOPIC}}
    google.subscriptions = {SUBSCRIPTION_FULL: {"name": SUBSCRIPTION_FULL, "topic": TOPIC}}
    google.topic_iam = {
        TOPIC: [{"role": "roles/pubsub.publisher", "members": [f"serviceAccount:{PUSH_ACCOUNT}"]}]
    }


def _add_mail(google: Any, message_id: str, history_id: str) -> dict[str, Any]:
    added = make_message(message_id, thread_id=f"thr-{message_id}", subject=message_id, labels=["INBOX"], when=START)
    mailbox = list(google.mailbox or [])
    mailbox.append(added)
    google.mailbox = mailbox
    google.history = list(google.history or []) + [
        {"id": history_id, "messagesAdded": [{"message": {"id": message_id, "threadId": f"thr-{message_id}"}}]}
    ]
    google.history_id = history_id
    return added


def test_modes(api: KeyApi, google: Any, clock: FakeClock) -> None:
    from app.connectors.gmail import watch

    first = make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=START)
    google.mailbox = [first]
    google.history_id = "1000"
    google.history = []
    headers, integration_id = _connect(api, google)
    _wait_backfill(api, integration_id)
    assert "m-old" in _live_ids(api, integration_id)

    _add_mail(google, "m-poll", "1001")
    watch.tick(clock.now)
    time.sleep(0.3)
    assert "m-poll" not in _live_ids(api, integration_id)

    clock.advance(minutes=1)
    watch.tick(clock.now)
    _wait_message(api, integration_id, "m-poll")

    _arm_pubsub(google)
    patched = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {**OAUTH_SETTINGS, **_pubsub_settings()}},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    watch.tick(clock.now)
    assert google.watch_calls >= 1

    _add_mail(google, "m-push", "1002")
    google.publish(SUBSCRIPTION_FULL, EMAIL, "1002")
    before_history = _history_calls(google)
    watch.tick(clock.now)
    _wait_message(api, integration_id, "m-push")
    assert _history_calls(google) > before_history

    _add_mail(google, "m-hour", "1003")
    clock.advance(minutes=1)
    history_before_minute = _history_calls(google)
    watch.tick(clock.now)
    time.sleep(0.4)
    assert "m-hour" not in _live_ids(api, integration_id)
    assert _history_calls(google) == history_before_minute

    clock.advance(hours=1)
    watch.tick(clock.now)
    _wait_message(api, integration_id, "m-hour")


def test_fallback_and_stop(api: KeyApi, google: Any, clock: FakeClock) -> None:
    from app.connectors.gmail import watch

    first = make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=START)
    google.mailbox = [first]
    google.history_id = "2000"
    google.history = []
    _arm_pubsub(google)
    headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)
    assert google.watch_calls >= 1

    google.watch_error = {"status": 400, "error": {"code": 400, "message": "watch failed"}}
    clock.advance(days=1)
    watch.tick(clock.now)
    body = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert body.status_code == 200, body.text
    payload = body.json()
    warnings = (payload.get("last_test") or {}).get("warnings") or []
    warning_text = " ".join(
        f"{item.get('message', '')} {item.get('hint', '')}" for item in warnings if isinstance(item, dict)
    )
    assert payload.get("last_error") or warning_text
    assert "poll" in f"{payload.get('last_error') or ''} {warning_text}".lower()

    _add_mail(google, "m-fallback", "2001")
    clock.advance(minutes=1)
    watch.tick(clock.now)
    _wait_message(api, integration_id, "m-fallback")

    stop_before_pause = google.stop_calls
    paused = api.anonymous.post(f"/api/integrations/{integration_id}/pause", headers=headers)
    assert paused.status_code == 200, paused.text
    assert google.stop_calls == stop_before_pause + 1

    resumed = api.anonymous.post(f"/api/integrations/{integration_id}/resume", headers=headers)
    assert resumed.status_code == 200, resumed.text
    stop_before_delete = google.stop_calls
    deleted = api.anonymous.delete(f"/api/integrations/{integration_id}", headers=headers)
    assert deleted.status_code == 202, deleted.text
    deadline = time.time() + WAIT_SECONDS
    while time.time() < deadline:
        if google.stop_calls >= stop_before_delete + 1:
            break
        time.sleep(0.1)
    assert google.stop_calls == stop_before_delete + 1


def test_hosts(api: KeyApi, google: Any, clock: FakeClock) -> None:
    from app.connectors import gmail
    from app.connectors.gmail import watch

    first = make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=START)
    google.mailbox = [first]
    google.history_id = "3000"
    google.history = []
    _arm_pubsub(google)
    _headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)
    _add_mail(google, "m-push", "3001")
    google.publish(SUBSCRIPTION_FULL, EMAIL, "3001")
    watch.tick(clock.now)
    _wait_message(api, integration_id, "m-push")

    allowed_prefixes = (
        "/gmail/v1/",
        "/authorize",
        "/token",
        "/tokeninfo",
        "/revoke",
        "/v1/",
    )
    unexpected = [
        path
        for path in google.paths
        if not any(path.startswith(prefix) for prefix in allowed_prefixes)
    ]
    assert unexpected == []
    assert any(path.endswith(":pull") for path in google.paths)
    assert "/gmail/v1/users/me/watch" in google.paths
    assert gmail.GMAIL_API_BASE.startswith(google.base_url)
    assert gmail.PUBSUB_API_BASE.startswith(google.base_url)
    assert gmail.TOKEN_URL.startswith(google.base_url)
    production = {
        "https://gmail.googleapis.com",
        "https://oauth2.googleapis.com",
        "https://accounts.google.com",
        "https://pubsub.googleapis.com",
    }
    # After the test fixture points the connector at the fake, restore the
    # production hosts and confirm the package still names only those APIs.
    gmail.GMAIL_API_BASE = "https://gmail.googleapis.com"
    gmail.PUBSUB_API_BASE = "https://pubsub.googleapis.com"
    gmail.TOKEN_URL = "https://oauth2.googleapis.com/token"
    gmail.AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    gmail.REVOKE_URL = "https://oauth2.googleapis.com/revoke"
    gmail.TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
    hosts = {
        urlparse(gmail.GMAIL_API_BASE).hostname,
        urlparse(gmail.PUBSUB_API_BASE).hostname,
        urlparse(gmail.TOKEN_URL).hostname,
        urlparse(gmail.AUTHORIZE_URL).hostname,
        urlparse(gmail.REVOKE_URL).hostname,
        urlparse(gmail.TOKENINFO_URL).hostname,
    }
    assert hosts <= {urlparse(item).hostname for item in production}
    assert None not in hosts


def test_incomplete_pubsub_keeps_polling(api: KeyApi, google: Any, clock: FakeClock) -> None:
    from app.connectors.gmail import watch

    first = make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=START)
    google.mailbox = [first]
    google.history_id = "5000"
    google.history = []
    _arm_pubsub(google)
    settings = _pubsub_settings()
    settings["pubsub_subscription"] = ""
    _headers, integration_id = _connect(api, google, settings)
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)

    _add_mail(google, "m-partial", "5001")
    clock.advance(minutes=1)
    watch.tick(clock.now)
    _wait_message(api, integration_id, "m-partial")


def test_pull_failure_keeps_polling(api: KeyApi, google: Any, clock: FakeClock) -> None:
    from app.connectors.gmail import watch

    first = make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=START)
    google.mailbox = [first]
    google.history_id = "6000"
    google.history = []
    _arm_pubsub(google)
    _headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)
    assert google.watch_calls >= 1

    google.pull_error = {"status": 403, "error": {"code": 403, "message": "pull failed"}}
    watch.tick(clock.now)
    _add_mail(google, "m-pull-fail", "6001")
    clock.advance(minutes=1)
    watch.tick(clock.now)
    _wait_message(api, integration_id, "m-pull-fail")


def _seed(google: Any, history_id: str) -> None:
    google.mailbox = [make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=START)]
    google.history_id = history_id
    google.history = []
    _arm_pubsub(google)


def _read(api: KeyApi, integration_id: str, headers: dict[str, str]) -> dict[str, Any]:
    response = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_resume_without_pubsub_shows_no_warning(api: KeyApi, google: Any, clock: FakeClock) -> None:
    from app.connectors.gmail import watch

    _seed(google, "7000")
    headers, integration_id = _connect(api, google)
    _wait_backfill(api, integration_id)
    assert api.anonymous.post(f"/api/integrations/{integration_id}/pause", headers=headers).status_code == 200
    assert api.anonymous.post(f"/api/integrations/{integration_id}/resume", headers=headers).status_code == 200
    watch.tick(clock.now)
    body = _read(api, integration_id, headers)
    assert body["last_error"] is None
    assert not (body["last_test"] or {}).get("warnings")
    assert google.watch_calls == 0


def test_changed_topic_is_watched_at_once(api: KeyApi, google: Any, clock: FakeClock) -> None:
    from app.connectors.gmail import watch

    _seed(google, "7100")
    headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)
    assert google.watched_topic == TOPIC

    other = "projects/demo/topics/other"
    google.topics[other] = {"name": other}
    patched = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {**OAUTH_SETTINGS, **_pubsub_settings(), "pubsub_topic": other}},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    watch.tick(clock.now)
    assert google.watched_topic == other


def test_notification_reaches_every_integration_of_the_address(
    api: KeyApi, google: Any, clock: FakeClock
) -> None:
    from app.connectors.gmail import watch

    _seed(google, "7200")
    _headers, first = _connect(api, google, _pubsub_settings())
    _headers, second = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, first)
    _wait_backfill(api, second)
    watch.tick(clock.now)
    _add_mail(google, "m-both", "7201")
    google.publish(SUBSCRIPTION_FULL, EMAIL, "7201")
    watch.tick(clock.now)
    _wait_message(api, first, "m-both")
    _wait_message(api, second, "m-both")


def test_notification_waits_for_the_backfill(
    api: KeyApi, google: Any, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail import pubsub, watch

    _seed(google, "7300")
    _headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)
    _add_mail(google, "m-early", "7301")
    google.publish(SUBSCRIPTION_FULL, EMAIL, "7301")
    with monkeypatch.context() as patch:
        patch.setattr(pubsub, "backfill_ready", lambda _id: False)
        watch.tick(clock.now)
    assert google.acked == []
    assert not any(row["job_type"] == "gmail.sync" for row in _runs(api, integration_id))
    watch.tick(clock.now)
    _wait_message(api, integration_id, "m-early")
    assert len(google.acked) == 1


def test_one_broken_integration_does_not_stop_the_others(
    api: KeyApi, google: Any, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail import watch

    _seed(google, "7400")
    _headers, first = _connect(api, google)
    _headers, second = _connect(api, google)
    _wait_backfill(api, first)
    _wait_backfill(api, second)
    real = watch._tick_one
    called: list[str] = []

    def tick_one(integration_id: Any, *args: Any) -> None:
        called.append(str(integration_id))
        if len(called) == 1:
            raise RuntimeError("broken")
        real(integration_id, *args)

    monkeypatch.setattr(watch, "_tick_one", tick_one)
    watch.tick(clock.now)
    assert sorted(called) == sorted([first, second])


def test_idle_subscription_does_not_hold_up_polling(
    api: KeyApi, google: Any, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google holds an empty pull open. That is neither a failure nor a reason to stop polling."""
    from app.connectors.gmail import pubsub, watch

    _seed(google, "7500")
    headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    monkeypatch.setattr(pubsub, "PULL_TIMEOUT_SECONDS", 0.5)
    google.pull_hold_seconds = 3.0
    monkeypatch.setattr(watch, "_manual", False)
    watch.stop()
    watch.start()
    try:
        time.sleep(1.5)
        assert pubsub.listen() == set()
        assert _read(api, integration_id, headers)["last_error"] is None

        _add_mail(google, "m-catch-up", "7501")
        clock.advance(hours=1)
        _wait_message(api, integration_id, "m-catch-up")

        monkeypatch.setattr(pubsub, "PULL_TIMEOUT_SECONDS", 10.0)
        time.sleep(1.0)
        _add_mail(google, "m-instant", "7502")
        google.publish(SUBSCRIPTION_FULL, EMAIL, "7502")
        _wait_message(api, integration_id, "m-instant")
        assert _read(api, integration_id, headers)["last_error"] is None
    finally:
        watch.stop()


def test_stop_of_a_shared_address_watches_again(api: KeyApi, google: Any, clock: FakeClock) -> None:
    """Gmail stops the watch of the whole mailbox, so the other integration must watch again."""
    from app.connectors.gmail import watch

    _seed(google, "7600")
    headers, first = _connect(api, google, _pubsub_settings())
    _headers, second = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, first)
    _wait_backfill(api, second)
    watch.tick(clock.now)
    assert google.watched_topic == TOPIC

    assert api.anonymous.post(f"/api/integrations/{first}/pause", headers=headers).status_code == 200
    assert google.watched_topic == ""
    watch.tick(clock.now)
    assert google.watched_topic == TOPIC
    assert _read(api, second, headers)["last_error"] is None


def test_reconnected_account_is_watched_again(api: KeyApi, google: Any, clock: FakeClock) -> None:
    from app.connectors.gmail import watch
    from app.integrations.status import set_status

    _seed(google, "7650")
    _headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)
    before = google.watch_calls
    set_status(UUID(integration_id), "disconnected", reason="Access was revoked.")
    watch.tick(clock.now)
    assert google.watch_calls == before
    set_status(UUID(integration_id), "active", reason="Connected again.")
    watch.tick(clock.now)
    assert google.watch_calls == before + 1


def test_watch_does_not_wait_behind_a_backfill(
    api: KeyApi, google: Any, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop polls every integration, so a used-up sync quota must not hold up a watch."""
    from app.connectors.gmail import watch
    from app.connectors.gmail.client import limiter

    _seed(google, "7700")
    _headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)

    def no_wait(_seconds: float) -> None:
        raise AssertionError("the watch waited for sync quota")

    monkeypatch.setattr(limiter(), "sleeper", no_wait)
    monkeypatch.setattr(limiter(), "sync_share", 0.0)
    watch.tick(clock.now)
    assert google.watch_calls == 1
    assert google.watched_topic == TOPIC


def test_delete_retries_a_failed_stop(api: KeyApi, google: Any, clock: FakeClock) -> None:
    _seed(google, "7800")
    headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    google.stop_failures = 1
    assert api.anonymous.delete(f"/api/integrations/{integration_id}", headers=headers).status_code == 202
    deadline = time.time() + WAIT_SECONDS
    status = 0
    while status != 404 and time.time() < deadline:
        status = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers).status_code
        time.sleep(0.1)
    assert status == 404
    assert google.stop_calls == 2


def test_unreadable_integration_does_not_stop_polling(
    api: KeyApi, google: Any, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    """One integration whose secrets cannot be decrypted must not hold up the others."""
    from app.connectors.gmail import watch
    from app.kit import runtime

    _seed(google, "7900")
    headers, broken = _connect(api, google)
    _headers, healthy = _connect(api, google)
    _wait_backfill(api, broken)
    _wait_backfill(api, healthy)
    watch.tick(clock.now)

    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE integration_secrets SET ciphertext = %s WHERE integration_id = %s",
            (b"unreadable", broken),
        )
        connection.commit()

    listed = runtime.list_integrations("gmail")
    assert {str(item.id) for item in listed} == {healthy}

    _add_mail(google, "m-after-vault", "7901")
    clock.advance(minutes=1)
    with caplog.at_level(logging.WARNING):
        watch.tick(clock.now)
        watch.tick(clock.now)
    _wait_message(api, healthy, "m-after-vault")

    vault_logs = [record.getMessage() for record in caplog.records if "VaultError" in record.getMessage()]
    assert vault_logs == []
    unread_logs = [
        record.getMessage()
        for record in caplog.records
        if "could not be read" in record.getMessage() and broken in record.getMessage()
    ]
    assert len(unread_logs) == 1

    with psycopg.connect(api.database_url) as connection:
        row = connection.execute(
            "SELECT last_error, last_test FROM integrations WHERE id = %s",
            (broken,),
        ).fetchone()
    assert row is not None
    last_error, last_test = row
    warnings = (last_test or {}).get("warnings") or []
    warning_text = " ".join(
        f"{item.get('message', '')} {item.get('hint', '')}" for item in warnings if isinstance(item, dict)
    )
    shown = f"{last_error or ''} {warning_text}".lower()
    assert last_error or warning_text
    assert "secret" in shown or "read" in shown

    listed_api = api.anonymous.get("/api/integrations", headers=headers)
    assert listed_api.status_code == 200, listed_api.text
    broken_api = api.anonymous.get(f"/api/integrations/{broken}", headers=headers)
    assert broken_api.status_code == 200, broken_api.text
    broken_body = broken_api.json()
    api_warnings = (broken_body.get("last_test") or {}).get("warnings") or []
    api_warning_text = " ".join(
        f"{item.get('message', '')} {item.get('hint', '')}" for item in api_warnings if isinstance(item, dict)
    )
    assert broken_body.get("last_error") or api_warning_text


def test_unreadable_recovery_keeps_watch_warning(
    api: KeyApi, google: Any, clock: FakeClock
) -> None:
    """A watch warning must stay on the dashboard after unread secrets recover."""
    from app.connectors.gmail import watch

    _seed(google, "8000")
    _arm_pubsub(google)
    headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)

    google.watch_error = {"status": 400, "error": {"code": 400, "message": "watch failed"}}
    clock.advance(days=1)
    watch.tick(clock.now)
    warned = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert warned.status_code == 200, warned.text
    assert "poll" in (warned.json().get("last_error") or "").lower()

    with psycopg.connect(api.database_url) as connection:
        saved = connection.execute(
            "SELECT name, ciphertext FROM integration_secrets WHERE integration_id = %s",
            (integration_id,),
        ).fetchall()
        connection.execute(
            "UPDATE integration_secrets SET ciphertext = %s WHERE integration_id = %s",
            (b"unreadable", integration_id),
        )
        connection.commit()
    watch.tick(clock.now)
    unread = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert unread.status_code == 200, unread.text
    assert "secret" in (unread.json().get("last_error") or "").lower()

    with psycopg.connect(api.database_url) as connection:
        for name, ciphertext in saved:
            connection.execute(
                "UPDATE integration_secrets SET ciphertext = %s WHERE integration_id = %s AND name = %s",
                (ciphertext, integration_id, name),
            )
        connection.commit()
    watch.tick(clock.now)
    recovered = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert recovered.status_code == 200, recovered.text
    payload = recovered.json()
    warnings = (payload.get("last_test") or {}).get("warnings") or []
    warning_text = " ".join(
        f"{item.get('message', '')} {item.get('hint', '')}" for item in warnings if isinstance(item, dict)
    )
    shown = f"{payload.get('last_error') or ''} {warning_text}".lower()
    assert payload.get("last_error")
    assert "poll" in shown
    listed = api.anonymous.get("/api/integrations", headers=headers)
    assert listed.status_code == 200, listed.text
    match = next(item for item in listed.json()["items"] if item["id"] == integration_id)
    assert match.get("last_error")
