from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer

from conftest import admin_environ, reset_database

OAUTH_SETTINGS = {
    "client_id": "gmail-client-uc59",
    "client_secret": "gmail-client-secret-uc59",
}
EMAIL = "quota.user@gmail.com"

# Google Gmail quota page, checked 28 December 2026.
QUOTA_UNITS = 6000
WINDOW_SECONDS = 60.0
SEND_COST = 100
GET_COST = 60
LIST_COST = 5
HISTORY_COST = 2
PROFILE_COST = 1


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
    from app.jobs.worker import stop_worker
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    gmail.point_at(google.base_url)
    reset_limiter()
    configure_limiter(limit=QUOTA_UNITS, window_seconds=WINDOW_SECONDS, sleeper=lambda _seconds: None)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.gmail"]
    try:
        with TestClient(app) as admin:
            stop_worker()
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


def _create(api: KeyApi, headers: dict[str, str]) -> dict[str, Any]:
    response = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "gmail", "name": "Gmail", "settings": OAUTH_SETTINGS},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _connect_url(api: KeyApi, headers: dict[str, str], integration_id: str) -> str:
    started = api.anonymous.post(f"/api/integrations/{integration_id}/connect", headers=headers)
    assert started.status_code == 200, started.text
    url: str = started.json()["authorization_url"]
    return url


def _provider_redirect(authorize_url: str) -> str:
    jumped = httpx.get(authorize_url, follow_redirects=False, timeout=5.0)
    assert jumped.status_code == 302, jumped.text
    location = jumped.headers["location"]
    parsed = urlparse(location)
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


def _complete(api: KeyApi, headers: dict[str, str], integration_id: str) -> None:
    authorize_url = _connect_url(api, headers, integration_id)
    callback = _provider_redirect(authorize_url)
    finished = api.anonymous.get(callback, headers=headers, follow_redirects=False)
    assert finished.status_code == 200, finished.text
    assert "Connected" in finished.text


def _connected(api: KeyApi, google: Any) -> tuple[dict[str, str], str]:
    headers = _manage(api)
    google.email = EMAIL
    created = _create(api, headers)
    _complete(api, headers, created["id"])
    return headers, created["id"]


def _with_client(integration_id: str) -> Any:
    from app.connectors.gmail.client import GmailClient
    from app.kit.context import set_vault_integration

    set_vault_integration(UUID(integration_id))
    return GmailClient(interactive=True), set_vault_integration


def _status(api: KeyApi, headers: dict[str, str], integration_id: str) -> str:
    response = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert response.status_code == 200, response.text
    status: str = response.json()["status"]
    return status


def test_error_map(api: KeyApi, google: Any) -> None:
    headers, integration_id = _connected(api, google)
    client, clear = _with_client(integration_id)
    codes: dict[str, str] = {}
    try:
        google.gmail_error = {
            "status": 401,
            "error": {
                "code": 401,
                "message": "Invalid Credentials",
                "errors": [{"reason": "authError", "message": "Invalid Credentials"}],
            },
        }
        google.refresh_invalid_grant = True
        with pytest.raises(Exception) as revoked:
            client.get_profile()
        codes["revoked"] = getattr(revoked.value, "code", "")
        assert "Reconnect" in str(getattr(revoked.value, "hint", ""))
        assert _status(api, headers, integration_id) == "disconnected"

        google.refresh_invalid_grant = False
        google.gmail_error = {
            "status": 403,
            "error": {
                "code": 403,
                "message": "Request had insufficient authentication scopes.",
                "status": "PERMISSION_DENIED",
                "details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}],
                "errors": [{"reason": "insufficientPermissions", "message": "Insufficient Permission"}],
            },
        }
        with pytest.raises(Exception) as scope:
            client.get_profile()
        codes["scope"] = getattr(scope.value, "code", "")
        details = getattr(scope.value, "details", None) or {}
        named = f"{getattr(scope.value, 'message', '')} {details}"
        assert "gmail.readonly" in named

        google.gmail_error = {
            "status": 429,
            "error": {
                "code": 429,
                "message": "Too many requests",
                "errors": [{"reason": "rateLimitExceeded", "message": "Rate Limit Exceeded"}],
            },
        }
        google.retry_after = "7"
        with pytest.raises(Exception) as limited:
            client.get_profile()
        codes["rate"] = getattr(limited.value, "code", "")
        headers_out = getattr(limited.value, "headers", None) or {}
        assert headers_out.get("Retry-After")

        google.gmail_error = None
        google.message_error = {
            "status": 404,
            "error": {
                "code": 404,
                "message": "Requested entity was not found.",
                "errors": [{"reason": "notFound", "message": "Requested entity was not found."}],
            },
        }
        with pytest.raises(Exception) as missing:
            client.get_message("missing-message")
        codes["missing"] = getattr(missing.value, "code", "")
    finally:
        clear(None)

    assert codes == {
        "revoked": "integration_disconnected",
        "scope": "provider_scope_missing",
        "rate": "rate_limited",
        "missing": "not_found",
    }


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self._lock = threading.Lock()

    def time(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds


class _GateSleep:
    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.waiting = threading.Event()
        self.release = threading.Event()
        self.block = False

    def __call__(self, seconds: float) -> None:
        if self.block:
            self.waiting.set()
            assert self.release.wait(timeout=5)
        self.clock.advance(seconds)


def _units_for(path: str) -> int:
    if path.endswith("/profile"):
        return PROFILE_COST
    if path.endswith("/messages/send"):
        return SEND_COST
    if path.endswith("/messages"):
        return LIST_COST
    if path.endswith("/history"):
        return HISTORY_COST
    if "/messages/" in path:
        return GET_COST
    return PROFILE_COST


def _max_units(events: list[tuple[float, int]], window: float) -> int:
    peak = 0
    for index, (start, _units) in enumerate(events):
        total = 0
        for stamp, units in events[index:]:
            if stamp - start >= window:
                break
            total += units
        peak = max(peak, total)
    return peak


def test_quota(api: KeyApi, google: Any) -> None:
    from app.connectors.gmail.client import GmailClient, configure_limiter
    from app.kit.context import set_vault_integration

    _headers, integration_id = _connected(api, google)
    clock = _Clock()
    sleeper = _GateSleep(clock)
    configure_limiter(clock=clock.time, sleeper=sleeper, limit=QUOTA_UNITS, window_seconds=WINDOW_SECONDS)
    recorded: list[tuple[float, int, str]] = []
    original = GmailClient._send

    def wrapped(self: GmailClient, method: str, path: str, **kwargs: Any) -> httpx.Response:
        recorded.append((clock.time(), _units_for(path), "api" if self.interactive else "sync"))
        return original(self, method, path, **kwargs)

    GmailClient._send = wrapped  # type: ignore[method-assign]
    set_vault_integration(UUID(integration_id))
    try:
        from app.kit import oauth

        token = oauth.access_token()
        sync = GmailClient(interactive=False, token=token, account=integration_id)
        api_client = GmailClient(interactive=True, token=token, account=integration_id)
        for _ in range(48):
            sync.send_message("c3luYw==")
        sleeper.block = True
        sync_done = threading.Event()
        sync_error: list[BaseException] = []

        def busy_sync() -> None:
            set_vault_integration(UUID(integration_id))
            try:
                sync.send_message("c3luYy1idXN5")
            except BaseException as exc:  # noqa: BLE001 - keep the thread failure for the test
                sync_error.append(exc)
            finally:
                sync_done.set()

        worker = threading.Thread(target=busy_sync)
        worker.start()
        assert sleeper.waiting.wait(timeout=5)
        before_api = len(recorded)
        api_client.get_profile()
        after_api = recorded[before_api:]
        assert after_api, "the API call must run while the sync is waiting"
        assert after_api[0][2] == "api"
        assert not sync_done.is_set()
        sleeper.release.set()
        worker.join(timeout=5)
        assert sync_error == []
        assert sync_done.is_set()
    finally:
        GmailClient._send = original  # type: ignore[method-assign]
        set_vault_integration(None)

    events = [(stamp, units) for stamp, units, _kind in recorded]
    assert events
    assert _max_units(events, 1.0) <= QUOTA_UNITS
    assert _max_units(events, WINDOW_SECONDS) <= QUOTA_UNITS
    first_window = [
        (stamp, units, kind) for stamp, units, kind in recorded if stamp < WINDOW_SECONDS
    ]
    sync_in_first_window = sum(units for _stamp, units, kind in first_window if kind == "sync")
    assert sync_in_first_window <= int(QUOTA_UNITS * 0.8)
    kinds = [kind for _stamp, _units, kind in recorded]
    api_index = kinds.index("api")
    assert "sync" in kinds[api_index + 1 :]


def test_sync_resumes_after_interactive_priority() -> None:
    from app.connectors.gmail.client import QuotaLimiter

    limiter = QuotaLimiter(limit=100, window_seconds=60.0, sync_share=0.8)
    limiter.acquire("acct", 10, interactive=False)
    held = threading.Event()
    release = threading.Event()

    def hold_interactive() -> None:
        with limiter._lock:
            limiter._interactive_waiting["acct"] += 1
        held.set()
        release.wait(timeout=5)
        with limiter._lock:
            limiter._interactive_waiting["acct"] = max(0, limiter._interactive_waiting["acct"] - 1)

    holder = threading.Thread(target=hold_interactive)
    holder.start()
    assert held.wait(timeout=2)
    done = threading.Event()

    def sync() -> None:
        limiter.acquire("acct", 5, interactive=False)
        done.set()

    worker = threading.Thread(target=sync)
    worker.start()
    release.set()
    assert done.wait(timeout=1), "sync must resume once the interactive call is no longer waiting"
    worker.join(timeout=1)
    holder.join(timeout=1)
