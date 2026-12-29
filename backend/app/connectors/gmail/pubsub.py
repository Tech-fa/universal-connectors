"""Pull Gmail Pub/Sub notifications and queue an incremental sync."""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from typing import Any

import httpx

from app.kit import jobs as kit_jobs
from app.kit import runtime, vault
from app.kit.errors import ApiError
from app.kit.vault import VaultError

from .connection_test import (
    CONNECTED_EMAIL,
    _pubsub_token,
    _subscription_name,
    pubsub_in_use,
)
from .resources import MESSAGE

logger = logging.getLogger(__name__)

MAX_MESSAGES = 20
PULL_TIMEOUT_SECONDS = 60.0
PULL_WAIT_SECONDS = 0.25
FAILED_PULL_WAIT_SECONDS = 5.0
STOP_WAIT_SECONDS = 2.0
crash_at: str | None = None


class _Listener:
    """One thread that waits on one pull subscription."""

    def __init__(self, subscription: str, settings: dict[str, Any]) -> None:
        self.subscription = subscription
        self.settings = settings
        self.failed = False
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, name="gmail-pubsub", daemon=True)

    def _run(self) -> None:
        while not self.stopping.is_set():
            try:
                self.failed = not _pull_subscription(self.subscription, self.settings, self.stopping)
            except Exception as exc:  # noqa: BLE001 - unread notifications are delivered again
                logger.warning("Gmail notifications could not be handled: %s", type(exc).__name__)
                self.failed = True
            self.stopping.wait(FAILED_PULL_WAIT_SECONDS if self.failed else PULL_WAIT_SECONDS)


_listeners: dict[str, _Listener] = {}


def listen() -> set[str]:
    """Keep one listener per configured subscription. Return subscriptions whose last pull failed.

    Pub/Sub holds a pull open while there is nothing to deliver, so a pull must
    not run on the thread that polls.
    """

    wanted = _subscriptions()
    for subscription in list(_listeners):
        if subscription not in wanted:
            _listeners.pop(subscription).stopping.set()
    for subscription, settings in wanted.items():
        listener = _listeners.get(subscription)
        if listener is None or not listener.thread.is_alive():
            listener = _Listener(subscription, settings)
            _listeners[subscription] = listener
            listener.thread.start()
        listener.settings = settings
    return {name for name, listener in _listeners.items() if listener.failed}


def stop_listening() -> None:
    """Stop every listener. A pull that is still waiting queues nothing when it returns."""

    stopped = list(_listeners.values())
    _listeners.clear()
    for listener in stopped:
        listener.stopping.set()
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    for listener in stopped:
        listener.thread.join(timeout=max(deadline - time.monotonic(), 0))


def pull_notifications() -> set[str]:
    """Pull each configured subscription once. Return subscriptions whose pull failed."""

    return {
        subscription
        for subscription, settings in _subscriptions().items()
        if not _pull_subscription(subscription, settings)
    }


def backfill_ready(integration_id: Any) -> bool:
    """Whether the backfill has finished, so an incremental sync has a place to start."""

    position = kit_jobs.read_position(integration_id, MESSAGE)
    return isinstance(position, dict) and bool(position.get("history_id")) and bool(position.get("complete"))


def _subscriptions() -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for integration in runtime.list_integrations("gmail"):
        if integration.status not in {"active", "error"} or not pubsub_in_use(integration.settings):
            continue
        subscription = _subscription_name(integration.settings)
        if subscription:
            found.setdefault(subscription, integration.settings)
    return found


def _pull_subscription(
    subscription: str,
    settings: dict[str, Any],
    stopping: threading.Event | None = None,
) -> bool:
    token = _pubsub_token(settings)
    if token is None:
        return False
    ok, received = _pubsub_post(f"{subscription}:pull", token, {"maxMessages": MAX_MESSAGES}, waits=True)
    if not ok:
        return False
    if stopping is not None and stopping.is_set():
        return True
    _maybe_crash("after_pull")
    messages = received.get("receivedMessages")
    if not isinstance(messages, list) or not messages:
        return True

    queued: set[Any] = set()
    ack_ids: list[str] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        ack_id = str(item.get("ackId") or "")
        email = _email_from_message(item.get("message"))
        integration_ids = integrations_for_email(email)
        for integration_id in integration_ids:
            if integration_id not in queued and _queue_sync(integration_id):
                queued.add(integration_id)
        if integration_ids:
            _maybe_crash("after_queue")
        # Pub/Sub delivers a notification again until it is acknowledged.
        if ack_id and queued.issuperset(integration_ids):
            ack_ids.append(ack_id)

    if ack_ids:
        _pubsub_post(f"{subscription}:acknowledge", token, {"ackIds": ack_ids})
        _maybe_crash("after_ack")
    return True


def _queue_sync(integration_id: Any) -> bool:
    if not backfill_ready(integration_id):
        return False
    try:
        return kit_jobs.request_sync(integration_id, MESSAGE, mode="incremental") is not None
    except ApiError:
        return False


def _email_from_message(raw: Any) -> str:
    if not isinstance(raw, dict):
        return ""
    data = raw.get("data")
    if not isinstance(data, str) or not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, json.JSONDecodeError):
        try:
            decoded = base64.b64decode(padded.encode("ascii"))
            payload = json.loads(decoded.decode("utf-8"))
        except (ValueError, json.JSONDecodeError):
            return ""
    if not isinstance(payload, dict):
        return ""
    email = payload.get("emailAddress")
    return email.strip() if isinstance(email, str) else ""


def integrations_for_email(email: str) -> list[Any]:
    """Running integrations connected to this address."""

    wanted = email.strip().lower()
    if not wanted:
        return []
    found: list[Any] = []
    for integration in runtime.list_integrations("gmail"):
        if integration.status not in {"active", "error"}:
            continue
        with runtime.bind(integration.id):
            try:
                stored = vault.get(CONNECTED_EMAIL)
            except VaultError:
                stored = None
        if isinstance(stored, str) and stored.strip().lower() == wanted:
            found.append(integration.id)
    return found


def _pubsub_post(
    resource: str,
    token: str,
    body: dict[str, Any],
    *,
    waits: bool = False,
) -> tuple[bool, dict[str, Any]]:
    from app.connectors.gmail import PUBSUB_API_BASE

    url = f"{PUBSUB_API_BASE.rstrip('/')}/v1/{resource}"
    try:
        response = httpx.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=body,
            timeout=httpx.Timeout(30.0, read=PULL_TIMEOUT_SECONDS if waits else 30.0),
        )
    except httpx.ReadTimeout:
        # An open pull with nothing to deliver ends this way. It is not a failure.
        return waits, {}
    except httpx.HTTPError:
        return False, {}
    if response.status_code >= 400:
        return False, {}
    try:
        payload = response.json()
    except ValueError:
        return True, {}
    return True, payload if isinstance(payload, dict) else {}


def _maybe_crash(step: str) -> None:
    if crash_at == step:
        raise RuntimeError(f"crash at {step}")
