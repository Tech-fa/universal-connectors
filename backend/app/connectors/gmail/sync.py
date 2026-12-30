"""Bring the Gmail store up to date from mailbox history."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from app.kit import jobs as kit_jobs
from app.kit import store as kit_store
from app.kit.errors import ApiError

from .backfill import (
    BATCH_SIZE,
    LIST_PAGE,
    SPAM_TRASH,
    _list_params,
    _store_labels,
)
from .client import GmailClient
from .parse import parse_message, thread_from_messages
from .resources import MESSAGE, THREAD

HISTORY_PAGE = 500


@dataclass(frozen=True)
class _Page:
    limit: int
    cursor: str | None


crash_at: str | None = None


def run_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """Apply Gmail history since the saved historyId, or resync when it is too old."""

    _maybe_crash("during_sync")
    context = kit_jobs.job_context()
    settings = dict(context.settings)
    integration_id = context.integration_id
    client = GmailClient(interactive=False)
    position = _position()
    start_id = str(position.get("history_id") or "")
    if not start_id:
        return _resync(payload, client, settings, integration_id, context.connector_slug)

    try:
        records, history_id = _read_history(client, start_id)
    except ApiError as exc:
        if exc.code == "not_found":
            return _resync(payload, client, settings, integration_id, context.connector_slug)
        raise

    stored, deleted, threads = _apply_history(
        client,
        settings,
        integration_id,
        records,
    )
    # Threads are rebuilt from the stored messages. Their ids are saved with the
    # position, so a sync that stops before that work is done finishes it next time.
    threads.update(str(item) for item in position.get("pending_threads") or [])
    position["history_id"] = history_id
    position["complete"] = True
    if threads:
        position["pending_threads"] = sorted(threads)
    _maybe_crash("before_commit")
    kit_jobs.commit_progress(
        position,
        resource=MESSAGE,
        upserts=[{"external_id": item["id"], "data": item} for item in stored if item.get("id")],
        deletes=deleted,
    )
    _maybe_crash("after_commit")
    _store_labels(client, integration_id)
    for thread_id in threads:
        _refresh_thread(integration_id, context.connector_slug, thread_id)
    if position.pop("pending_threads", None):
        kit_jobs.save_position(position, resource=MESSAGE)
    return {"ok": True, "history_id": history_id, "resync": False}


def _resync(
    payload: dict[str, Any],
    client: GmailClient,
    settings: dict[str, Any],
    integration_id: Any,
    connector_slug: str,
) -> dict[str, Any]:
    """Reload in-scope mail, drop messages that are gone, then save the new historyId."""

    del payload
    kit_jobs.begin_full_load()
    position = _position()
    old_id = str(position.get("history_id") or "")
    profile = client.get_profile()
    history_id = str(profile.get("historyId") or old_id)
    _store_labels(client, integration_id)

    stored_ids: set[str] = set()
    threads: set[str] = set()
    page_token: str | None = None
    while True:
        listing = client.list_messages(**_list_params(settings, page_token, BATCH_SIZE, window=False))
        stored: list[dict[str, Any]] = []
        for item in listing.get("messages") or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            parsed = _fetch_message(client, str(item["id"]))
            if parsed is None:
                continue
            thread_id = str(parsed.get("threadId") or "")
            if thread_id:
                threads.add(thread_id)
            if not _included(parsed, settings):
                continue
            stored.append(parsed)
            stored_ids.add(str(parsed["id"]))
        position = _position()
        # "complete" stays as it is: a resync that fails must not stop polling.
        position["history_id"] = old_id
        position["page_token"] = None
        kit_jobs.commit_progress(
            position,
            resource=MESSAGE,
            upserts=[{"external_id": item["id"], "data": item} for item in stored if item.get("id")],
        )
        next_token = listing.get("nextPageToken")
        if not next_token:
            break
        page_token = str(next_token)

    deletes: list[str] = []
    for row in _live_records(integration_id, connector_slug, MESSAGE):
        external_id = str(row.get("external_id") or "")
        raw = row.get("data")
        data = raw if isinstance(raw, dict) else {}
        thread_id = str(data.get("threadId") or "")
        if thread_id:
            threads.add(thread_id)
        if external_id and external_id not in stored_ids:
            deletes.append(external_id)
    kit_jobs.commit_progress(_position(), resource=MESSAGE, deletes=deletes)
    _maybe_crash("resync")
    _store_labels(client, integration_id)
    for thread_id in threads:
        _refresh_thread(integration_id, connector_slug, thread_id)
    for row in _live_records(integration_id, connector_slug, THREAD):
        thread_id = str(row.get("external_id") or "")
        if thread_id:
            _refresh_thread(integration_id, connector_slug, thread_id)
    # The new historyId is saved last, so a resync that stops early runs again.
    position = _position()
    position["history_id"] = history_id
    position["complete"] = True
    position["page_token"] = None
    position.pop("pending_threads", None)
    kit_jobs.save_position(position, resource=MESSAGE)
    return {"ok": True, "history_id": history_id, "resync": True}


def _maybe_crash(step: str) -> None:
    if crash_at == step:
        raise RuntimeError(f"crash at {step}")


def _read_history(client: GmailClient, start_id: str) -> tuple[list[dict[str, Any]], str]:
    records: list[dict[str, Any]] = []
    history_id = start_id
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {"maxResults": HISTORY_PAGE}
        if page_token:
            params["pageToken"] = page_token
        listing = client.list_history(start_id, **params)
        history_id = str(listing.get("historyId") or history_id)
        for item in listing.get("history") or []:
            if isinstance(item, dict):
                records.append(item)
        next_token = listing.get("nextPageToken")
        if not next_token:
            break
        page_token = str(next_token)
    return records, history_id


def _apply_history(
    client: GmailClient,
    settings: dict[str, Any],
    integration_id: Any,
    records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str], set[str]]:
    actions: dict[str, str] = {}
    threads: set[str] = set()
    for record in records:
        for item in record.get("messagesAdded") or []:
            message_id, thread_id = _history_ids(item)
            if thread_id:
                threads.add(thread_id)
            if message_id:
                actions[message_id] = "store"
        for item in record.get("messagesDeleted") or []:
            message_id, thread_id = _history_ids(item)
            if not thread_id and message_id:
                thread_id = _stored_thread_id(integration_id, message_id)
            if thread_id:
                threads.add(thread_id)
            if message_id:
                actions[message_id] = "delete"
        for key in ("labelsAdded", "labelsRemoved"):
            for item in record.get(key) or []:
                message_id, thread_id = _history_ids(item)
                if thread_id:
                    threads.add(thread_id)
                if message_id and actions.get(message_id) != "delete":
                    actions[message_id] = "store"

    stored: list[dict[str, Any]] = []
    deleted: list[str] = []
    for message_id, action in actions.items():
        if action == "delete":
            deleted.append(message_id)
            thread_id = _stored_thread_id(integration_id, message_id)
            if thread_id:
                threads.add(thread_id)
            continue
        parsed = _fetch_message(client, message_id)
        if parsed is None:
            continue
        thread_id = str(parsed.get("threadId") or "")
        if thread_id:
            threads.add(thread_id)
        if _included(parsed, settings):
            stored.append(parsed)
        else:
            deleted.append(message_id)
    return stored, deleted, threads


def _fetch_message(client: GmailClient, message_id: str) -> dict[str, Any] | None:
    try:
        raw = client.get_message(message_id, format="full")
    except ApiError as exc:
        if exc.code == "not_found":
            return None
        raise
    return parse_message(raw)


def _included(parsed: dict[str, Any], settings: dict[str, Any]) -> bool:
    labels = {str(item) for item in (parsed.get("labelIds") or []) if item}
    chosen = {str(item) for item in (settings.get("labels") or []) if item}
    if chosen:
        return not labels.isdisjoint(chosen)
    return labels.isdisjoint(SPAM_TRASH)


def _history_ids(item: Any) -> tuple[str, str]:
    message = item.get("message") if isinstance(item, dict) else None
    if not isinstance(message, dict):
        return "", ""
    return str(message.get("id") or ""), str(message.get("threadId") or "")


def _stored_thread_id(integration_id: Any, message_id: str) -> str:
    stored = kit_store.get(integration_id, MESSAGE, message_id)
    if stored and isinstance(stored.get("data"), dict):
        return str(stored["data"].get("threadId") or "")
    return ""


def _refresh_thread(integration_id: Any, connector_slug: str, thread_id: str) -> None:
    if not thread_id:
        return
    messages: list[dict[str, Any]] = []
    cursor: str | None = None
    query = kit_store.RecordQuery(
        filters=(kit_store.Filter(path="threadId", operator="eq", value=thread_id),)
    )
    while True:
        page = kit_store.list_records(
            integration_id,
            connector_slug,
            MESSAGE,
            query,
            cast(Any, _Page(limit=LIST_PAGE, cursor=cursor)),
        )
        for item in page["items"]:
            data = item.get("data")
            if isinstance(data, dict):
                messages.append(data)
        cursor = page.get("next_cursor")
        if not cursor:
            break
    if not messages:
        kit_store.soft_delete(integration_id, THREAD, thread_id)
        return
    kit_store.upsert(integration_id, THREAD, thread_id, thread_from_messages(thread_id, messages))


def _live_records(integration_id: Any, connector_slug: str, resource: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = kit_store.list_records(
            integration_id,
            connector_slug,
            resource,
            kit_store.RecordQuery(),
            cast(Any, _Page(limit=LIST_PAGE, cursor=cursor)),
        )
        items.extend(page["items"])
        cursor = page.get("next_cursor")
        if not cursor:
            break
    return items


def _position() -> dict[str, Any]:
    saved = kit_jobs.get_position(MESSAGE)
    if isinstance(saved, dict):
        return dict(saved)
    return {}
