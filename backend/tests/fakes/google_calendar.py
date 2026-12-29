"""The Google Calendar part of the fake Google server.

It keeps to the rules of the real API that matter for a sync: a sync token cannot be sent with a time
range, the other parameters must stay the same, a token is given only on the last page, and changes
since a token include cancelled events with little more than their id.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

Answer = tuple[int, dict[str, Any], dict[str, str]]

NOT_WITH_SYNC_TOKEN = {"timeMin", "timeMax", "orderBy", "q", "updatedMin", "iCalUID"}
ROOT = "/calendar/v3"


class FakeCalendar:
    def __init__(self) -> None:
        self.calendars: list[dict[str, Any]] = []
        self.events: dict[str, dict[str, dict[str, Any]]] = {}
        self.busy: dict[str, dict[str, Any]] = {}
        self.page_size = 250
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.bodies: list[dict[str, Any]] = []
        # Answers to give before the real one, in order: (part of the path, status, body, headers).
        self.failures: list[tuple[str, int, dict[str, Any], dict[str, str]]] = []
        self.refused: set[str] = set()
        self._changed: dict[tuple[str, str], int] = {}
        self._tokens: dict[str, tuple[str, int, dict[str, str]]] = {}
        self._clock = 0

    def add_calendar(self, calendar_id: str, **fields: Any) -> None:
        entry = {
            "kind": "calendar#calendarListEntry",
            "id": calendar_id,
            "summary": calendar_id,
            "timeZone": "America/Toronto",
            "accessRole": "owner",
            **fields,
        }
        self.calendars = [item for item in self.calendars if item["id"] != calendar_id] + [entry]
        self.events.setdefault(calendar_id, {})

    def remove_calendar(self, calendar_id: str) -> None:
        self.calendars = [item for item in self.calendars if item["id"] != calendar_id]

    def put(self, calendar_id: str, event: dict[str, Any]) -> None:
        """Add or change an event."""

        self._note(calendar_id, event["id"])
        self.events[calendar_id][event["id"]] = {
            "kind": "calendar#event",
            "status": "confirmed",
            "updated": "2026-01-02T03:04:05.000Z",
            **event,
        }

    def cancel(self, calendar_id: str, event_id: str, *, keep_details: bool = False) -> None:
        """Google promises only the id, but often still sends the details."""

        self._note(calendar_id, event_id)
        kept = self.events[calendar_id].get(event_id, {})
        self.events[calendar_id][event_id] = {
            "id": event_id,
            "status": "cancelled",
            **{
                key: value
                for key, value in kept.items()
                if key in {"recurringEventId", "originalStartTime"} or (keep_details and key not in {"id", "status"})
            },
        }

    def forget(self, calendar_id: str, event_id: str) -> None:
        """Drop an event without telling the sync tokens, as when a series replaces it."""

        self.events[calendar_id].pop(event_id, None)

    def expire_tokens(self) -> None:
        self._tokens.clear()

    def fail(self, path: str, status: int, reason: str = "", *, times: int = 1, retry_after: str = "") -> None:
        body = {"error": {"code": status, "message": reason or "Failed", "errors": [{"reason": reason}]}}
        headers = {"Retry-After": retry_after} if retry_after else {}
        self.failures += [(path, status, body, headers)] * times

    def event_calls(self) -> list[dict[str, str]]:
        return [query for _method, path, query in self.calls if path.endswith("/events")]

    def _note(self, calendar_id: str, event_id: str) -> None:
        self._clock += 1
        self._changed[(calendar_id, event_id)] = self._clock

    def answer(self, method: str, path: str, query: dict[str, str], body: bytes, *, known: bool) -> Answer:
        self.calls.append((method, unquote(path), query))
        if not known:
            return _error(401, "authError", "Invalid Credentials")
        for index, (part, status, failure, headers) in enumerate(self.failures):
            if part in unquote(path):
                del self.failures[index]
                return status, failure, headers
        parts = [unquote(part) for part in path.removeprefix(ROOT).strip("/").split("/")]
        if method == "GET" and parts[:3] == ["users", "me", "calendarList"]:
            return self._calendar_list(parts, query)
        if method == "GET" and parts[0] == "calendars" and parts[2:3] == ["events"]:
            calendar_id = parts[1]
            if calendar_id not in self.events or calendar_id in self.refused:
                return _error(404, "notFound", "Not Found")
            if len(parts) == 3:
                return self._list_events(calendar_id, query)
            found = self.events[calendar_id].get(parts[3])
            return (200, found, {}) if found else _error(404, "notFound", "Not Found")
        if method == "POST" and parts == ["freeBusy"]:
            return self._free_busy(json.loads(body))
        return _error(404, "notFound", "Not Found")

    def _calendar_list(self, parts: list[str], query: dict[str, str]) -> Answer:
        if len(parts) == 4:
            wanted = parts[3]
            for item in self.calendars:
                if item["id"] == wanted or (wanted == "primary" and item.get("primary")):
                    return 200, item, {}
            return _error(404, "notFound", "Not Found")
        first = int(query.get("pageToken") or 0)
        size = min(self.page_size, int(query.get("maxResults") or 100))
        answer: dict[str, Any] = {"items": self.calendars[first : first + size]}
        if first + size < len(self.calendars):
            answer["nextPageToken"] = str(first + size)
        return 200, answer, {}

    def _list_events(self, calendar_id: str, query: dict[str, str]) -> Answer:
        fixed = {key: value for key, value in query.items() if key in {"singleEvents", "maxResults"}}
        since = 0
        token = query.get("syncToken")
        if token is not None:
            if NOT_WITH_SYNC_TOKEN & query.keys():
                return _error(400, "invalid", "Sync token cannot be used with other query restrictions.")
            if token not in self._tokens:
                return _error(410, "fullSyncRequired", "Sync token is no longer valid, a full sync is required.")
            owner, since, first_fixed = self._tokens[token]
            if owner != calendar_id or fixed != first_fixed:
                return _error(400, "invalid", "The parameters differ from the first sync.")
        for name in ("timeMin", "timeMax"):
            if name in query and datetime.fromisoformat(query[name]).tzinfo is None:
                return _error(400, "badRequest", "Bad Request")
        found = [
            event
            for event_id, event in self.events[calendar_id].items()
            if (
                self._changed.get((calendar_id, event_id), 0) > since
                if token is not None
                else event["status"] != "cancelled" and _touches(event, query)
            )
        ]
        first = int(query.get("pageToken") or 0)
        size = min(self.page_size, int(query.get("maxResults") or 250))
        answer: dict[str, Any] = {"items": found[first : first + size], "timeZone": "America/Toronto"}
        if first + size < len(found):
            answer["nextPageToken"] = str(first + size)
        else:
            issued = f"sync-{len(self._tokens)}-{self._clock}"
            self._tokens[issued] = (calendar_id, self._clock, fixed)
            answer["nextSyncToken"] = issued
        return 200, answer, {}

    def _free_busy(self, body: dict[str, Any]) -> Answer:
        self.bodies.append(body)
        if datetime.fromisoformat(body["timeMax"]) - datetime.fromisoformat(body["timeMin"]) > timedelta(days=90):
            return _error(400, "timeRangeTooLong", "The requested time range is too long.")
        missing = {"errors": [{"domain": "global", "reason": "notFound"}], "busy": []}
        return 200, {"calendars": {item["id"]: self.busy.get(item["id"], missing) for item in body["items"]}}, {}


def _touches(event: dict[str, Any], query: dict[str, str]) -> bool:
    if "timeMin" in query and _instant(event["end"]) <= datetime.fromisoformat(query["timeMin"]):
        return False
    return not ("timeMax" in query and _instant(event["start"]) >= datetime.fromisoformat(query["timeMax"]))


def _instant(point: dict[str, str]) -> datetime:
    if "dateTime" in point:
        return datetime.fromisoformat(point["dateTime"])
    return datetime.fromisoformat(point["date"]).replace(tzinfo=timezone.utc)


def _error(status: int, reason: str, message: str) -> Answer:
    return status, {"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}, {}
