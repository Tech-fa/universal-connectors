"""Bring the Gmail store up to date from mailbox history."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from app.kit import jobs as kit_jobs
from app.kit import store as kit_store
from app.kit.errors import ApiError

from .backfill import (
    LIST_PAGE,
    SPAM_TRASH,
    _list_params,
    _message_limit,
    _store_labels,
    run_backfill,
)
from .client import GmailClient
from .parse import parse_message, thread_from_messages
from .resources import MESSAGE, THREAD

HISTORY_PAGE = 500


@dataclass(frozen=True)
class _Page:
    limit: int
    cursor: str | None


def run_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """Apply Gmail history since the saved historyId, or resync when it is too old."""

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
    position["history_id"] = history_id
    position["complete"] = True
    kit_jobs.commit_progress(
        position,
        resource=MESSAGE,
        upserts=[{"external_id": item["id"], "data": item} for item in stored if item.get("id")],
        deletes=deleted,
    )
    _store_labels(client, integration_id)
    for thread_id in threads:
        _refresh_thread(integration_id, context.connector_slug, thread_id)
    return {"ok": True, "history_id": history_id, "resync": False}


def _resync(
    payload: dict[str, Any],
    client: GmailClient,
    settings: dict[str, Any],
    integration_id: Any,
    connector_slug: str,
) -> dict[str, Any]:
    """Reload the mailbox the same way as backfill, then drop messages that are gone."""

    position = _position()
    position["complete"] = True
    position["page_token"] = None
    kit_jobs.save_position(position, resource=MESSAGE)
    result = run_backfill(payload)
    stored_ids = {str(item["id"]) for item in _listed_messages(client, settings)}
    deletes: list[str] = []
    threads: set[str] = set()
    for row in _live_records(integration_id, connector_slug, MESSAGE):
        external_id = str(row.get("external_id") or "")
        raw = row.get("data")
        data = raw if isinstance(raw, dict) else {}
        thread_id = str(data.get("threadId") or "")
        if thread_id:
            threads.add(thread_id)
        if external_id and external_id not in stored_ids:
            deletes.append(external_id)
    history_id = str((_position().get("history_id") or result.get("history_id") or ""))
    position = _position()
    position["history_id"] = history_id
    position["complete"] = True
    kit_jobs.commit_progress(position, resource=MESSAGE, deletes=deletes)
    _store_labels(client, integration_id)
    for thread_id in threads:
        _refresh_thread(integration_id, connector_slug, thread_id)
    for row in _live_records(integration_id, connector_slug, THREAD):
        thread_id = str(row.get("external_id") or "")
        if thread_id:
            _refresh_thread(integration_id, connector_slug, thread_id)
    return {"ok": True, "history_id": history_id, "resync": True}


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


def _listed_messages(client: GmailClient, settings: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    page_token: str | None = None
    limit = _message_limit(settings)
    while True:
        remaining = None if limit is None else max(limit - len(found), 0)
        if remaining == 0:
            break
        page_size = 50 if remaining is None else min(50, remaining)
        listing = client.list_messages(**_list_params(settings, page_token, page_size))
        for item in listing.get("messages") or []:
            if isinstance(item, dict) and item.get("id"):
                found.append(item)
                if limit is not None and len(found) >= limit:
                    break
        next_token = listing.get("nextPageToken")
        if not next_token or (limit is not None and len(found) >= limit):
            break
        page_token = str(next_token)
    return found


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
