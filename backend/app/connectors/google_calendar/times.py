"""Read the times a caller sends, and work out free time."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo

from app.kit.errors import ApiError

from .parse import start_of_day

DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")

Span = tuple[datetime, datetime]


def read_time(text: str, *, name: str, where: tzinfo, end_of_day: bool = False) -> datetime:
    """An ISO 8601 time with an offset, or a date in the time zone of the account.

    A date that closes a range includes that whole day.
    """

    value = text.strip()
    try:
        if DATE_ONLY.fullmatch(value):
            day = date.fromisoformat(value) + timedelta(days=1 if end_of_day else 0)
            return start_of_day(day, where).astimezone(timezone.utc)
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is not None:
            return moment.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ApiError("invalid_request", f"{name} must be an ISO 8601 time or a date.") from exc
    raise ApiError(
        "invalid_request",
        f"{name} must include a time zone.",
        hint="Add an offset such as Z or -05:00 (send + as %2B), or send only a date.",
    )


def merge(spans: list[Span]) -> list[Span]:
    """Join spans that overlap or touch, in order of time."""

    merged: list[Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def free_between(opens: datetime, closes: datetime, busy: list[Span], *, at_least: timedelta) -> list[Span]:
    """The gaps between merged busy spans that are long enough."""

    gaps: list[Span] = []
    cursor = opens
    for start, end in [*busy, (closes, closes)]:
        gap_end = min(start, closes)
        if gap_end > cursor and gap_end - cursor >= at_least:
            gaps.append((cursor, gap_end))
        cursor = max(cursor, end)
    return gaps
