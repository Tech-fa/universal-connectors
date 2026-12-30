"""Turn Google's calendars and events into the stored shapes."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone, tzinfo
from datetime import time as clock_time
from typing import Any
from zoneinfo import ZoneInfo

CANCELLED = "cancelled"
MAX_EXTERNAL_ID = 512  # the length of the external_id column


def event_key(calendar_id: str, event_id: str) -> str:
    """The stored id of an event. The same event id can be in several calendars."""

    key = f"{calendar_id}/{event_id}"
    if len(key) <= MAX_EXTERNAL_ID:
        return key
    # An imported event can have an id of up to 1,024 characters.
    return f"{calendar_id}/sha256-{hashlib.sha256(event_id.encode()).hexdigest()}"


def zone(name: Any) -> tzinfo:
    """The named time zone, or UTC when the name is missing or unknown."""

    try:
        return ZoneInfo(str(name)) if name else timezone.utc
    except (KeyError, ValueError, OSError):
        return timezone.utc


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def start_of_day(day: date, where: tzinfo) -> datetime:
    return datetime.combine(day, clock_time(), where)


def parse_calendar(raw: dict[str, Any], *, synced: bool) -> dict[str, Any]:
    return {
        "id": str(raw["id"]),
        "name": _text(raw.get("summaryOverride")) or _text(raw.get("summary")),
        "description": _text(raw.get("description")),
        "timeZone": _text(raw.get("timeZone")) or "UTC",
        "primary": bool(raw.get("primary")),
        "accessRole": _text(raw.get("accessRole")),
        "synced": synced,
    }


def parse_event(raw: dict[str, Any], *, calendar_id: str, time_zone: str) -> dict[str, Any] | None:
    """The stored shape of an event, or None when Google sent no usable time for it."""

    start = _moment(raw.get("start"), time_zone)
    if start is None:
        return None
    end = _moment(raw.get("end"), time_zone) or start
    start_raw = raw["start"]
    all_day = "dateTime" not in start_raw
    attendees = [_attendee(item) for item in raw.get("attendees") or [] if isinstance(item, dict)]
    original = _moment(raw.get("originalStartTime"), time_zone)
    return {
        "id": str(raw["id"]),
        "calendarId": calendar_id,
        "status": _text(raw.get("status")) or "confirmed",
        "title": _text(raw.get("summary")),
        "description": _text(raw.get("description")),
        "location": _text(raw.get("location")),
        "start": iso(start),
        "end": iso(end),
        "allDay": all_day,
        "startDate": _text(start_raw.get("date")) if all_day else "",
        "endDate": _text((raw.get("end") or {}).get("date")) if all_day else "",
        "timeZone": _text(start_raw.get("timeZone")) or time_zone,
        "recurringEventId": _text(raw.get("recurringEventId")),
        "originalStart": iso(original) if original else "",
        "recurrence": [_text(rule) for rule in raw.get("recurrence") or []],
        "organizerEmail": _email(raw.get("organizer")),
        "attendees": attendees,
        "attendeeEmails": [item["email"] for item in attendees if item["email"]],
        "myResponse": next((item["response"] for item in attendees if item["self"]), ""),
        "busy": raw.get("transparency") != "transparent",
        "visibility": _text(raw.get("visibility")) or "default",
        "eventType": _text(raw.get("eventType")) or "default",
        "meetingUrl": _meeting_url(raw),
        "url": _text(raw.get("htmlLink")),
        "createdAt": _text(raw.get("created")),
        "updatedAt": _text(raw.get("updated")),
    }


def provider_updated_at(raw: dict[str, Any]) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(raw.get("updated")))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def _moment(point: Any, time_zone: str) -> datetime | None:
    """A Google start or end. An all-day date begins at midnight in the calendar's time zone."""

    if not isinstance(point, dict):
        return None
    try:
        if point.get("dateTime"):
            moment = datetime.fromisoformat(str(point["dateTime"]))
            return moment if moment.tzinfo else moment.replace(tzinfo=zone(point.get("timeZone") or time_zone))
        if point.get("date"):
            return start_of_day(date.fromisoformat(str(point["date"])), zone(time_zone))
    except ValueError:
        return None
    return None


def _attendee(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "email": _email(raw),
        "name": _text(raw.get("displayName")),
        "response": _text(raw.get("responseStatus")) or "needsAction",
        "organizer": bool(raw.get("organizer")),
        "optional": bool(raw.get("optional")),
        "resource": bool(raw.get("resource")),
        "self": bool(raw.get("self")),
    }


def _email(person: Any) -> str:
    """Lower case, so one filter value finds every spelling."""

    return _text(person.get("email")).lower() if isinstance(person, dict) else ""


def _meeting_url(raw: dict[str, Any]) -> str:
    if raw.get("hangoutLink"):
        return _text(raw["hangoutLink"])
    conference = raw.get("conferenceData")
    entries = conference.get("entryPoints") if isinstance(conference, dict) else None
    for entry in entries or []:
        if isinstance(entry, dict) and entry.get("entryPointType") == "video":
            return _text(entry.get("uri"))
    return ""


def _text(value: Any) -> str:
    # Postgres refuses a NUL character, and one such event must not stop the whole sync.
    return value.replace("\x00", "") if isinstance(value, str) else ""
