"""Gmail polling schedule, mailbox watch, daily renewal, and fallback."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from app.kit import jobs as kit_jobs
from app.kit import runtime, vault
from app.kit.errors import ApiError
from app.kit.vault import VaultError

from .client import GmailClient
from .connection_test import CONNECTED_EMAIL, _subscription_name, pubsub_in_use
from .pubsub import backfill_ready, integrations_for_email, listen, pull_notifications, stop_listening
from .resources import MESSAGE

logger = logging.getLogger(__name__)

WATCH_STATE = "gmail_watch"
WARNING_FIELD = "watch"
WARNING_MESSAGE = "Gmail watch could not be renewed. This integration is polling."
WARNING_HINT = "Check the Pub/Sub topic, subscription, and service account, then wait for the next renewal."
UNREADABLE_FIELD = "secrets"
UNREADABLE_MESSAGE = "This integration's secrets could not be read. Polling is skipped for it."
UNREADABLE_HINT = "Restore MASTER_KEYS so the secrets can be decrypted, or delete this integration and connect it again."
RENEW_EVERY = timedelta(days=1)
CATCH_UP = timedelta(hours=1)
# Statuses of an integration whose account is not connected. Its watch may be gone.
UNCONNECTED = frozenset({"connecting", "disconnected"})
NOT_CONNECTED_CODES = frozenset({"integration_disconnected", "integration_not_ready"})
LOOP_WAIT_SECONDS = 0.25
FAILED_LOOP_WAIT_SECONDS = 5.0

_stop = threading.Event()
_thread: threading.Thread | None = None
_lock = threading.Lock()
_manual = False
_reported_unreadable: set[UUID] = set()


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
    stop_listening()
    _reported_unreadable.clear()


def use_manual_clock() -> None:
    """Let tests drive tick() instead of the background loop."""

    global _manual
    _manual = True
    stop()


def tick(now: datetime | None = None) -> None:
    """Run one poll, watch, renewal, and Pub/Sub pass."""

    _poll_all(now or runtime.now(), pull_notifications())


def _poll_all(when: datetime, failed_pulls: set[str]) -> None:
    _show_unreadable()
    for integration in runtime.list_integrations("gmail"):
        if integration.status not in {"active", "error"} | UNCONNECTED:
            continue
        with runtime.bind(integration.id):
            try:
                if integration.status in UNCONNECTED:
                    _forget_watch()
                    continue
                _tick_one(integration.id, integration.settings, when, failed_pulls)
            except Exception as exc:  # noqa: BLE001 - one integration must not stop the others
                logger.warning("Gmail polling failed for %s: %s", integration.id, type(exc).__name__)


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
    if pubsub_in_use(settings):
        _ensure_watch(integration_id, settings, runtime.now(), force=True)
    if backfill_ready(integration_id):
        kit_jobs.request_sync(integration_id, MESSAGE, mode="incremental")


def on_delete() -> None:
    """Stop the mailbox watch before the integration is removed.

    A failure is raised, so the delete job tries again and then names the step.
    """

    try:
        GmailClient(interactive=True).stop()
    except ApiError as exc:
        if exc.code not in NOT_CONNECTED_CODES:
            raise
        return
    _forget_shared_watches()


def _loop() -> None:
    while not _stop.is_set():
        wait = LOOP_WAIT_SECONDS
        if not _manual:
            try:
                _poll_all(runtime.now(), listen())
            except Exception as exc:  # noqa: BLE001 - the loop must outlive any one failure
                logger.warning("Gmail polling failed: %s", type(exc).__name__)
                wait = FAILED_LOOP_WAIT_SECONDS
        _stop.wait(wait)


def _show_unreadable() -> None:
    """Show the problem on integrations whose secrets cannot be read, once."""

    current = set(runtime.unreadable_integration_ids("gmail"))
    for integration_id in current:
        if integration_id in _reported_unreadable:
            continue
        logger.warning("Gmail secrets could not be read for %s", integration_id)
        runtime.note_warning(
            integration_id,
            field=UNREADABLE_FIELD,
            message=UNREADABLE_MESSAGE,
            hint=UNREADABLE_HINT,
        )
        _reported_unreadable.add(integration_id)
    recovered = _reported_unreadable - current
    for integration_id in recovered:
        _reported_unreadable.discard(integration_id)
        runtime.clear_warning(
            integration_id,
            field=UNREADABLE_FIELD,
            message=UNREADABLE_MESSAGE,
        )


def _tick_one(
    integration_id: UUID,
    settings: dict[str, Any],
    now: datetime,
    failed_pulls: set[str],
) -> None:
    if pubsub_in_use(settings):
        subscription = _subscription_name(settings)
        if not subscription or subscription in failed_pulls:
            state = _load_state()
            attempted = _parse_time(state.get("watch_attempt_at"))
            if state.get("healthy") or attempted is None or attempted + _form_interval(settings) <= now:
                _fail_watch(integration_id, now)
        else:
            _ensure_watch(integration_id, settings, now)
    else:
        state = _load_state()
        if state.get("watch_attempt_at"):
            _stop_watch()
            _save_state({"last_poll_at": state.get("last_poll_at")})
            runtime.clear_warning(integration_id, field=WARNING_FIELD, message=WARNING_MESSAGE)

    if not backfill_ready(integration_id):
        return
    interval = _poll_interval(settings)
    state = _load_state()
    last_poll = _parse_time(state.get("last_poll_at"))
    if last_poll is None:
        state["last_poll_at"] = now.isoformat()
        _save_state(state)
        return
    if last_poll + interval > now:
        return

    if kit_jobs.request_sync(integration_id, MESSAGE, mode="incremental") is None:
        # A sync is already queued or running. It may have read history before
        # the newest mail, so poll again as soon as it ends.
        return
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
    if state.get("topic") and state["topic"] != topic:
        # Gmail refuses a second topic until the first watch is stopped.
        _stop_watch()
        state = _load_state()
        force = True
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
    state["topic"] = topic
    _save_state(state)
    try:
        # Interactive, so a long backfill cannot use up the quota this waits for
        # and hold up polling for every integration.
        result = GmailClient(interactive=True).watch(topic)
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
    except Exception as exc:  # noqa: BLE001 - pause still continues
        logger.warning("Gmail watch could not be stopped: %s", type(exc).__name__)
    else:
        _forget_shared_watches()
    state = _load_state()
    state["healthy"] = False
    try:
        _save_state(state)
    except VaultError:
        return


def _forget_watch() -> None:
    """Watch again at the next chance, and poll at the form interval until then."""

    state = _load_state()
    if not state.get("healthy"):
        return
    state["healthy"] = False
    state["watch_attempt_at"] = None
    _save_state(state)


def _forget_shared_watches() -> None:
    """Gmail stops the watch of the whole mailbox, so others on that address watch again."""

    try:
        stopped = _bound_id()
        email = vault.get(CONNECTED_EMAIL)
    except VaultError:
        return
    for integration_id in integrations_for_email(email if isinstance(email, str) else ""):
        if integration_id != stopped:
            with runtime.bind(integration_id):
                _forget_watch()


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
