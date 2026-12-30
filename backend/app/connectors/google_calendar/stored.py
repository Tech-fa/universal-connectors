"""Read this connector's stored records."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

from app.kit import store

from .resources import CALENDAR, EVENT, SLUG

PAGE = 500


def stored_calendars(integration_id: Any) -> list[dict[str, Any]]:
    return [item["data"] for item in _records(integration_id, CALENDAR)]


def stored_event_keys(integration_id: Any, *filters: store.Filter) -> set[str]:
    return {str(item["external_id"]) for item in stored_events(integration_id, *filters)}


def stored_events(integration_id: Any, *filters: store.Filter) -> Iterator[dict[str, Any]]:
    return _records(integration_id, EVENT, *filters)


def find_calendars(calendars: list[dict[str, Any]], wanted: str) -> list[dict[str, Any]]:
    """The calendar with this id, or ``primary``. Otherwise every calendar with this exact name."""

    for calendar in calendars:
        if calendar["id"] == wanted or (wanted == "primary" and calendar["primary"]):
            return [calendar]
    return [calendar for calendar in calendars if calendar["name"] == wanted]


def _records(integration_id: Any, resource: str, *filters: store.Filter) -> Iterator[dict[str, Any]]:
    # Sorted by id, so the pages stay the same while records change.
    query = store.RecordQuery(filters=filters, sort="id")
    cursor: str | None = None
    while True:
        page: Any = SimpleNamespace(limit=PAGE, cursor=cursor)
        listed = store.list_records(integration_id, SLUG, resource, query, page)
        yield from listed["items"]
        cursor = listed["next_cursor"]
        if not cursor:
            return
