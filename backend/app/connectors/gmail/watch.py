"""Gmail polling schedule, mailbox watch, daily renewal, and fallback."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from app.kit import jobs as kit_jobs
from app.kit import runtime, vault
from app.kit.errors import ApiError
from app.kit.vault import VaultError

from .client import GmailClient
from .connection_test import _subscription_name, pubsub_in_use
from .pubsub import pull_notifications
from .resources import MESSAGE

WATCH_STATE = "gmail_watch"
WARNING_FIELD = "watch"
WARNING_MESSAGE = "Gmail watch could not be renewed. This integration is polling."
WARNING_HINT = "Check the Pub/Sub topic, subscription, and service account, then wait for the next renewal."
RENEW_EVERY = timedelta(days=1)
CATCH_UP = timedelta(hours=1)
LOOP_WAIT_SECONDS = 0.25

_stop = threading.Event()
_thread: threading.Thread | None = None
_lock = threading.Lock()
_manual = False


def start() -> None:
    """Start the Gmail poll and Pub/Sub loop."""

    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="gmail-watch", daemon=True)
        _thread.start()


def stop() -> None:
    """Stop the Gmail poll and Pub/Sub loop."""

    global _thread
    with _lock:
        _stop.set()
        thread = _thread
        _thread = None
    if thread is not None:
        thread.join(timeout=5)


def use_manual_clock() -> None:
    """Let tests drive tick() instead of the background loop."""

    global _manual
    _manual = True
    stop()


def tick(now: datetime | None = None) -> None:
    """Run one poll, watch, renewal, and Pub/Sub pass."""

    when = now or runtime.now()
    failed_pulls = pull_notifications()
    for integration in runtime.list_integrations("gmail"):
        if integration.status not in {"active", "error"}:
            continue
        with runtime.bind(integration.id):
            _tick_one(
                integration.id,
                integration.settings,
                integration.last_sync_at,
                when,
                failed_pulls,
            )


def on_pause() -> None:
    """Stop the mailbox watch when a user pauses the integration."""

    _stop_watch()


def on_resume() -> None:
    """Watch again after resume when Pub/Sub is filled in."""

    try:
        integration_id = _bound_id()
    except VaultError:
        return
    settings = _settings_for(integration_id)
    if settings is None:
        return
    _ensure_watch(integration_id, settings, runtime.now(), force=True)
    if _backfill_ready():
        kit_jobs.request_sync(integration_id, MESSAGE, mode="incremental")



def on_delete() -> None:
    """Stop the mailbox watch before the integration is removed."""

    _stop_watch()


def watch_healthy(integration_id: UUID) -> bool:
    state = _load_state()
    return bool(state.get("healthy"))


def _loop() -> None:
    while not _stop.is_set():
        if not _manual:
            try:
                tick()
            except Exception:  # noqa: BLE001 - the loop must outlive any one failure
                pass
        _stop.wait(LOOP_WAIT_SECONDS)


def _tick_one(
    integration_id: UUID,
    settings: dict[str, Any],
    last_sync_at: datetime | None,
    now: datetime,
    failed_pulls: set[str],
) -> None:
    del last_sync_at

    if pubsub_in_use(settings):
        subscription = _subscription_name(settings)
        if not subscription or subscription in failed_pulls:
            _fail_watch(integration_id, now)
        else:
            _ensure_watch(integration_id, settings, now)
    else:
        state = _load_state()
        if state.get("healthy"):
            _stop_watch()
            state = _load_state()
            state["healthy"] = False
            _save_state(state)
            runtime.clear_warning(integration_id, field=WARNING_FIELD, message=WARNING_MESSAGE)

    if not _backfill_ready():
        return
    interval = _poll_interval(settings)
    state = _load_state()
    last_poll = _parse_time(state.get("last_poll_at"))
    if last_poll is None:
        state["last_poll_at"] = now.isoformat()
        _save_state(state)
        return
    if last_poll.tzinfo is None:
        last_poll = last_poll.replace(tzinfo=now.tzinfo)
    if last_poll + interval > now:
        return

    kit_jobs.request_sync(integration_id, MESSAGE, mode="incremental")
    state = _load_state()
    state["last_poll_at"] = now.isoformat()
    _save_state(state)



def _ensure_watch(
    integration_id: UUID,
    settings: dict[str, Any],
    now: datetime,
    *,
    force: bool = False,
) -> None:
    topic = str(settings.get("pubsub_topic") or "").strip()
    if not topic or not _subscription_name(settings):
        _fail_watch(integration_id, now)
        return
    state = _load_state()
    renewed = _parse_time(state.get("renewed_at"))
    attempted = _parse_time(state.get("watch_attempt_at"))
    if (
        not force
        and state.get("healthy")
        and renewed is not None
        and renewed + RENEW_EVERY > now
    ):
        return
    retry_every = _form_interval(settings)
    if (
        not force
        and not state.get("healthy")
        and attempted is not None
        and attempted + retry_every > now
    ):
        return
    state["watch_attempt_at"] = now.isoformat()
    _save_state(state)
    try:
        result = GmailClient(interactive=False).watch(topic)
    except Exception:  # noqa: BLE001 - a failed watch falls back to polling
        _fail_watch(integration_id, now)
        return
    expiration = result.get("expiration")
    state = _load_state()
    state["healthy"] = True
    state["renewed_at"] = now.isoformat()
    state["watch_attempt_at"] = now.isoformat()
    state["expiration"] = str(expiration or "")
    _save_state(state)
    runtime.clear_warning(integration_id, field=WARNING_FIELD, message=WARNING_MESSAGE)


def _fail_watch(integration_id: UUID, now: datetime) -> None:
    state = _load_state()
    state["healthy"] = False
    state["watch_attempt_at"] = now.isoformat()
    _save_state(state)
    runtime.note_warning(
        integration_id,
        field=WARNING_FIELD,
        message=WARNING_MESSAGE,
        hint=WARNING_HINT,
    )


def _stop_watch() -> None:
    try:
        GmailClient(interactive=True).stop()
    except (ApiError, Exception):  # noqa: BLE001 - pause and delete still continue
        pass
    state = _load_state()
    state["healthy"] = False
    try:
        _save_state(state)
    except VaultError:
        return


def _poll_interval(settings: dict[str, Any]) -> timedelta:
    if _load_state().get("healthy"):
        return CATCH_UP
    return _form_interval(settings)


def _form_interval(settings: dict[str, Any]) -> timedelta:
    minutes = settings.get("poll_interval_minutes")
    try:
        value = int(minutes) if minutes is not None else 1
    except (TypeError, ValueError):
        value = 1
    return timedelta(minutes=max(value, 1))


def _backfill_ready() -> bool:
    try:
        context_id = _bound_id()
    except VaultError:
        return False
    position = kit_jobs.read_position(context_id, MESSAGE)
    return isinstance(position, dict) and bool(position.get("history_id")) and bool(position.get("complete"))



def _load_state() -> dict[str, Any]:
    try:
        raw = vault.get(WATCH_STATE)
    except VaultError:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _save_state(state: dict[str, Any]) -> None:
    vault.set(WATCH_STATE, json.dumps(state))


def _parse_time(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed


def _bound_id() -> UUID:
    from app.kit.context import get_vault_integration

    return get_vault_integration()


def _settings_for(integration_id: UUID) -> dict[str, Any] | None:
    for integration in runtime.list_integrations("gmail"):
        if integration.id == integration_id:
            return integration.settings
    return None
