"""Cursor pagination, the same for every list endpoint.

A list route takes ``page: PageParams`` and returns ``paginate(...)`` for a database query, or
``paginate_items(...)`` for a list in memory. A cursor holds the sort value and id of the last item
sent. The next page starts after that pair, so rows added or removed meanwhile do not shift it.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any, TypedDict

from fastapi import Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import Select, literal, tuple_
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.errors import ApiError

DEFAULT_LIMIT = 50
MAX_LIMIT = 500


class ListPage(TypedDict):
    items: list[dict[str, Any]]
    next_cursor: str | None


class PageOf[T](BaseModel):
    """``ListPage`` for the API description."""

    items: list[T] = Field(description="The items of this page. Empty when nothing matches.")
    next_cursor: str | None = Field(
        description="Send this as `cursor` to get the next page. Null on the last page.",
        examples=["WyIyMDI2LTAxLTAyVDAzOjA0OjA1KzAwOjAwIiwgIjdjOWU2Njc5Il0"],
    )


@dataclass(frozen=True)
class Page:
    limit: int
    cursor: str | None


def page_params(
    # The range is checked below and only described here, because it is answered with 400, not 422.
    limit: Annotated[
        int,
        Query(
            description=f"Items per page, 1 to {MAX_LIMIT}.",
            json_schema_extra={"minimum": 1, "maximum": MAX_LIMIT},
            examples=[DEFAULT_LIMIT],
        ),
    ] = DEFAULT_LIMIT,
    cursor: Annotated[
        str | None,
        Query(
            description="`next_cursor` from the previous page. Leave out for the first page.",
            examples=["WyIyMDI2LTAxLTAyVDAzOjA0OjA1KzAwOjAwIiwgIjdjOWU2Njc5Il0"],
        ),
    ] = None,
) -> Page:
    if not 1 <= limit <= MAX_LIMIT:
        raise ApiError("invalid_limit", f"limit must be from 1 to {MAX_LIMIT}.")
    return Page(limit, cursor)


PageParams = Annotated[Page, Depends(page_params)]


def encode_cursor(value: Any, item_id: Any) -> str:
    pair = [value.isoformat() if isinstance(value, datetime) else value, str(item_id)]
    return base64.urlsafe_b64encode(json.dumps(pair).encode()).decode().rstrip("=")


def decode_cursor(cursor: str, value_type: type, id_type: type) -> tuple[Any, Any]:
    """Return the sort value and id, or raise ``invalid_cursor``."""

    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value, item_id = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        return _restore(value, value_type), _restore(item_id, id_type)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise ApiError("invalid_cursor") from exc


def _restore(value: Any, wanted: type) -> Any:
    if wanted is datetime or wanted is uuid.UUID:
        if not isinstance(value, str):
            raise TypeError("expected text")
        if wanted is uuid.UUID:
            return uuid.UUID(value)
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            raise ValueError("expected a time zone")
        return moment.astimezone(timezone.utc)  # Postgres refuses some offsets
    if type(value) is not wanted:
        raise TypeError(f"expected {wanted.__name__}")
    if isinstance(value, str):
        value.encode()  # raises on a lone surrogate, which Postgres refuses like NUL
        if "\x00" in value:
            raise ValueError("unexpected NUL")
    return value


def paginate[T](
    session: Session,
    query: Select[T],
    page: Page,
    *,
    sort: InstrumentedAttribute[Any],
    row_id: InstrumentedAttribute[Any],
    serialize: Callable[[T], dict[str, Any]],
    descending: bool = True,
) -> ListPage:
    """Return one page of ``query``, which must have no order or limit of its own.

    ``sort`` must not be nullable: Postgres leaves rows with NULL out of the comparison.
    """

    if page.cursor is not None:
        value, last_id = decode_cursor(page.cursor, sort.type.python_type, row_id.type.python_type)
        position = tuple_(sort, row_id)
        last = tuple_(literal(value, sort.type), literal(last_id, row_id.type))
        query = query.where(position < last if descending else position > last)
    order = (sort.desc(), row_id.desc()) if descending else (sort.asc(), row_id.asc())
    rows = list(session.scalars(query.order_by(*order).limit(page.limit + 1)))
    return _list_page(
        rows, page.limit, serialize, lambda row: (getattr(row, sort.key), getattr(row, row_id.key))
    )


def paginate_items[T](
    items: Iterable[T],
    page: Page,
    *,
    key: Callable[[T], tuple[str, str]],
    serialize: Callable[[T], dict[str, Any]],
) -> ListPage:
    """Return one page of a list in memory, sorted by ``key``: the sort value and a unique id."""

    rows = sorted(items, key=key)
    if page.cursor is not None:
        last = decode_cursor(page.cursor, str, str)
        rows = [row for row in rows if key(row) > last]
    return _list_page(rows, page.limit, serialize, key)


def _list_page[T](
    rows: list[T],
    limit: int,
    serialize: Callable[[T], dict[str, Any]],
    key: Callable[[T], tuple[Any, Any]],
) -> ListPage:
    """``rows`` holds more than ``limit`` rows when there is a next page."""

    shown = rows[:limit]
    return {
        "items": [serialize(row) for row in shown],
        "next_cursor": encode_cursor(*key(shown[-1])) if len(rows) > limit else None,
    }
