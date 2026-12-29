"""Pull Gmail Pub/Sub notifications and queue an incremental sync."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx

from app.kit import jobs as kit_jobs
from app.kit import runtime, vault
from app.kit.vault import VaultError

from .connection_test import (
    CONNECTED_EMAIL,
    _pubsub_token,
    _subscription_name,
    pubsub_in_use,
)
from .resources import MESSAGE

MAX_MESSAGES = 20
crash_at: str | None = None


def pull_notifications() -> set[str]:
    """Pull each configured subscription once. Return subscriptions whose pull failed."""

    failed: set[str] = set()
    seen: set[str] = set()
    for integration in runtime.list_integrations("gmail"):
        if integration.status not in {"active", "error"}:
            continue
        if not pubsub_in_use(integration.settings):
            continue
        subscription = _subscription_name(integration.settings)
        if not subscription or subscription in seen:
            continue
        seen.add(subscription)
        if not _pull_subscription(subscription, integration.settings):
            failed.add(subscription)
    return failed


def _pull_subscription(subscription: str, settings: dict[str, Any]) -> bool:
    token = _pubsub_token(settings)
    if token is None:
        return False
    ok, received = _pubsub_post(f"{subscription}:pull", token, {"maxMessages": MAX_MESSAGES})
    if not ok:
        return False
    _maybe_crash("after_pull")
    messages = received.get("receivedMessages") if isinstance(received, dict) else None
    if not isinstance(messages, list) or not messages:
        return True

    queued: list[str] = []
    ack_ids: list[str] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        ack_id = str(item.get("ackId") or "")
        email = _email_from_message(item.get("message"))
        integration_id = _integration_for_email(email) if email else None
        if integration_id is None:
            if ack_id:
                ack_ids.append(ack_id)
            continue
        if str(integration_id) not in queued:
            started = kit_jobs.request_sync(integration_id, MESSAGE, mode="incremental")
            if started is None:
                continue
            queued.append(str(integration_id))
        _maybe_crash("after_queue")
        if ack_id:
            ack_ids.append(ack_id)

    if ack_ids:
        _pubsub_post(f"{subscription}:acknowledge", token, {"ackIds": ack_ids})
        _maybe_crash("after_ack")
    return True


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


def _integration_for_email(email: str) -> Any:
    wanted = email.strip().lower()
    if not wanted:
        return None
    for integration in runtime.list_integrations("gmail"):
        if integration.status not in {"active", "error"}:
            continue
        with runtime.bind(integration.id):
            try:
                stored = vault.get(CONNECTED_EMAIL)
            except VaultError:
                stored = None
        if isinstance(stored, str) and stored.strip().lower() == wanted:
            return integration.id
    return None


def _pubsub_post(resource: str, token: str, body: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    from app.connectors.gmail import PUBSUB_API_BASE

    url = f"{PUBSUB_API_BASE.rstrip('/')}/v1/{resource}"
    try:
        response = httpx.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=body,
            timeout=30.0,
        )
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
