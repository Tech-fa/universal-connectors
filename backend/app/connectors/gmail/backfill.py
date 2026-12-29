"""Load the chosen part of a Gmail mailbox into the record store."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, cast

from app.kit import jobs as kit_jobs
from app.kit import store as kit_store

from .client import GmailClient
from .parse import parse_label, parse_message, thread_from_messages
from .resources import LABEL, MESSAGE, THREAD

BATCH_SIZE = 50
LIST_PAGE = 500
SPAM_TRASH = frozenset({"SPAM", "TRASH"})


@dataclass(frozen=True)
class _Page:
    limit: int
    cursor: str | None


def run_backfill(payload: dict[str, Any]) -> dict[str, Any]:
    """Fetch messages within the form limits, store them, and save the starting historyId."""

    del payload
    context = kit_jobs.job_context()
    settings = dict(context.settings)
    integration_id = context.integration_id
    client = GmailClient(interactive=False)
    position = _position()
    # A finished backfill that is started again is a new full load. An unfinished
    # one continues from the last saved page.
    if position.get("complete"):
        position = {}
    resuming = bool(position.get("history_id")) and (
        int(position.get("done") or 0) > 0 or bool(position.get("page_token"))
    )

    if not position.get("history_id"):
        profile = client.get_profile()
        position["history_id"] = str(profile.get("historyId") or "")
        position.setdefault("done", 0)
        position.setdefault("total", 0)
        position.setdefault("page_token", None)
        position.setdefault("page_base", 0)
        position["complete"] = False
        kit_jobs.save_position(position, resource=MESSAGE)

    _store_labels(client, integration_id)
    if resuming:
        # A retry is a full run: records this try does not write are deleted.
        # Re-write messages stored before the stop so they stay.
        _keep_stored_messages(context.connector_slug, integration_id)

    limit = _message_limit(settings)
    done = int(position.get("done") or 0)
    page_token = position.get("page_token")
    total = int(position.get("total") or 0)
    threads: dict[str, list[dict[str, Any]]] = {}

    while True:
        remaining = None if limit is None else max(limit - done, 0)
        if remaining == 0:
            break
        page_size = BATCH_SIZE if remaining is None else min(BATCH_SIZE, remaining)
        listing = client.list_messages(**_list_params(settings, page_token, page_size))
        if not total:
            estimate = listing.get("resultSizeEstimate")
            total = int(estimate) if estimate is not None else 0
            if limit is not None:
                total = min(total, limit) if total else limit
            position["total"] = total
        ids = [str(item.get("id")) for item in (listing.get("messages") or []) if isinstance(item, dict) and item.get("id")]
        if remaining is not None:
            ids = ids[:remaining]
        page_base = done
        stored: list[dict[str, Any]] = []
        for message_id in ids:
            raw = client.get_message(message_id, format="full")
            parsed = parse_message(raw)
            stored.append(parsed)
            thread_id = str(parsed.get("threadId") or "")
            if thread_id:
                threads.setdefault(thread_id, []).append(parsed)
            done += 1
            position["done"] = done
            position["total"] = max(total, done)
            position["page_base"] = page_base
        next_token = listing.get("nextPageToken")
        position["page_token"] = str(next_token) if next_token else None
        position["done"] = done
        position["total"] = max(int(position.get("total") or 0), done)
        kit_jobs.commit_progress(
            position,
            resource=MESSAGE,
            upserts=[{"external_id": item["id"], "data": item} for item in stored if item.get("id")],
        )
        for thread_id, messages in threads.items():
            _store_thread(integration_id, thread_id, messages)
        threads.clear()
        if not next_token or not ids:
            break
        if limit is not None and done >= limit:
            break
        page_token = str(next_token)

    position["complete"] = True
    position["page_token"] = None
    position["done"] = done
    position["total"] = max(int(position.get("total") or 0), done)
    kit_jobs.save_position(position, resource=MESSAGE)
    return {
        "ok": True,
        "history_id": position.get("history_id"),
        "done": position.get("done"),
        "total": position.get("total"),
    }


def _position() -> dict[str, Any]:
    saved = kit_jobs.get_position(MESSAGE)
    if isinstance(saved, dict):
        return dict(saved)
    return {}


def _keep_stored_messages(connector_slug: str, integration_id: Any) -> None:
    cursor: str | None = None
    while True:
        page = kit_store.list_records(
            integration_id,
            connector_slug,
            MESSAGE,
            kit_store.RecordQuery(),
            cast(Any, _Page(limit=LIST_PAGE, cursor=cursor)),
        )
        for item in page["items"]:
            external_id = str(item.get("external_id") or "")
            data = item.get("data")
            if external_id and isinstance(data, dict):
                kit_store.upsert(integration_id, MESSAGE, external_id, data)
        cursor = page.get("next_cursor")
        if not cursor:
            break


def _store_labels(client: GmailClient, integration_id: Any) -> None:
    payload = client.list_labels()
    for item in payload.get("labels") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        label_id = str(item["id"])
        detail = item
        if "messagesTotal" not in item or "messagesUnread" not in item:
            detail = client.get_label(label_id)
        parsed = parse_label(detail)
        kit_store.upsert(integration_id, LABEL, parsed["id"], parsed)


def _store_thread(integration_id: Any, thread_id: str, fresh: list[dict[str, Any]]) -> None:
    messages = list(fresh)
    seen = {str(item.get("id") or "") for item in fresh}
    existing = kit_store.get(integration_id, THREAD, thread_id)
    if existing and isinstance(existing.get("data"), dict):
        for message_id in existing["data"].get("messageIds") or []:
            key = str(message_id)
            if not key or key in seen:
                continue
            stored = kit_store.get(integration_id, MESSAGE, key)
            if stored and isinstance(stored.get("data"), dict):
                messages.append(stored["data"])
                seen.add(key)
    kit_store.upsert(integration_id, THREAD, thread_id, thread_from_messages(thread_id, messages))


def _message_limit(settings: dict[str, Any]) -> int | None:
    if (settings.get("backfill") or "last_days") == "last_messages":
        count = settings.get("backfill_count")
        if count is None:
            return None
        try:
            value = int(count)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None
    return None


def _list_params(
    settings: dict[str, Any],
    page_token: Any,
    page_size: int,
    *,
    window: bool = True,
) -> dict[str, Any]:
    params: dict[str, Any] = {"maxResults": page_size}
    if page_token:
        params["pageToken"] = str(page_token)
    labels = [str(item) for item in (settings.get("labels") or []) if item]
    if any(label.upper() in SPAM_TRASH for label in labels):
        params["includeSpamTrash"] = "true"
    query: list[str] = []
    after = _after_date(settings) if window else None
    if after is not None:
        query.append(_after_query(after))
    if len(labels) == 1:
        params["labelIds"] = labels[0]
    elif len(labels) > 1:
        query.append("(" + " OR ".join(f"label:{label}" for label in labels) + ")")
    if query:
        params["q"] = " ".join(query)
    return params


def _after_date(settings: dict[str, Any]) -> date | None:
    mode = settings.get("backfill") or "last_days"
    if mode == "since_date":
        raw = settings.get("backfill_since")
        if not raw:
            return None
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError:
            return None
    if mode == "last_days":
        days = settings.get("backfill_days")
        try:
            count = int(days) if days is not None else 30
        except (TypeError, ValueError):
            count = 30
        if count < 1:
            count = 30
        return datetime.now(timezone.utc).date() - timedelta(days=count)
    return None


def _after_query(start: date) -> str:
    # Gmail `after:` is exclusive, so the day before keeps mail from the start date.
    previous = start - timedelta(days=1)
    return f"after:{previous.year}/{previous.month:02d}/{previous.day:02d}"
