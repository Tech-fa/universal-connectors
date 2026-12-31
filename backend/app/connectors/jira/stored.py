"""Read this connector's stored records."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

from app.kit import store

from .resources import SLUG

PAGE = 500


def stored_records(integration_id: Any, resource: str, *filters: store.Filter) -> Iterator[dict[str, Any]]:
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


def stored_ids(integration_id: Any, resource: str, *filters: store.Filter) -> set[str]:
    return {str(item["external_id"]) for item in stored_records(integration_id, resource, *filters)}
