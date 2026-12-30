"""One Google Calendar HTTP client: token refresh, retries, and mapped errors.

Google allows 600 calls a minute for each user and 10,000 a minute for each project (quota page,
checked 29 December 2026). A sync reads up to 500 events in one call, so it stays far below that and the
client only reacts: it waits and retries when Google asks, and a job that is still refused is
paused until the time Google named.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import httpx

from app.kit import oauth, runtime
from app.kit.errors import ApiError, RateLimitError
from app.kit.jobs import job_context

from .errors import (
    disconnected_error,
    is_quota_error,
    map_calendar_error,
    rate_limited_error,
    retry_after_seconds,
    unavailable_error,
)

API_PATH = "/calendar/v3"
READ_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
EVENTS_PAGE = 500
CALENDARS_PAGE = 250
RETRIES = 3
BACKOFF_START_SECONDS = 1.0
# A caller is waiting for the answer, so a longer wait is handed back with Retry-After instead.
LONGEST_WAIT_SECONDS = 8.0
# Google counts calls by the minute, so a paused job starts again after at least that long.
JOB_PAUSE_SECONDS = 60.0

_sleep: Callable[[float], None] = time.sleep


class SyncTokenExpired(Exception):
    """Google no longer accepts the sync token. The calendar must be read again in full."""


def set_sleeper(sleeper: Callable[[float], None] | None) -> None:
    """Replace the wait between tries in tests. Pass None to wait for real again."""

    global _sleep
    _sleep = sleeper or time.sleep


class CalendarClient:
    """Authorized read calls for the integration that is bound now."""

    def __init__(self, *, timeout: float = 30.0) -> None:
        self._timeout = timeout

    def list_calendars(self) -> list[dict[str, Any]]:
        """Every calendar in the account's list. Hidden ones are left out."""

        found: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {"maxResults": CALENDARS_PAGE}
            if page_token:
                params["pageToken"] = page_token
            page = self._call("GET", "/users/me/calendarList", params=params, what="calendar list")
            found.extend(item for item in page.get("items") or [] if item.get("id"))
            page_token = page.get("nextPageToken")
            if not page_token:
                return found

    def primary_calendar(self) -> dict[str, Any]:
        """The main calendar. Its id is the address of the account."""

        return self._call("GET", "/users/me/calendarList/primary", what="primary calendar")

    def list_events(
        self,
        calendar_id: str,
        *,
        time_min: str | None = None,
        time_max: str | None = None,
        sync_token: str | None = None,
        page_token: str | None = None,
    ) -> dict[str, Any]:
        """One page of events. Repeating events come as single events.

        Google refuses a time range together with a sync token, and wants the other parameters
        to stay the same between the first sync and the later ones.
        """

        params: dict[str, Any] = {"singleEvents": "true", "maxResults": EVENTS_PAGE}
        for name, value in (
            ("timeMin", time_min),
            ("timeMax", time_max),
            ("syncToken", sync_token),
            ("pageToken", page_token),
        ):
            if value:
                params[name] = value
        return self._call(
            "GET",
            f"/calendars/{quote(calendar_id, safe='')}/events",
            params=params,
            what=f"calendar {calendar_id}",
        )

    def get_event(self, calendar_id: str, event_id: str) -> dict[str, Any]:
        return self._call(
            "GET",
            f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
            what=f"event {event_id} in calendar {calendar_id}",
        )

    def free_busy(self, calendar_ids: list[str], *, time_min: str, time_max: str) -> dict[str, Any]:
        """Busy times of each calendar, by id."""

        answer = self._call(
            "POST",
            "/freeBusy",
            json={
                "timeMin": time_min,
                "timeMax": time_max,
                "calendarExpansionMax": len(calendar_ids),
                "items": [{"id": calendar_id} for calendar_id in calendar_ids],
            },
            what="free/busy answer",
        )
        calendars = answer.get("calendars")
        return calendars if isinstance(calendars, dict) else {}

    def _call(
        self,
        method: str,
        path: str,
        *,
        what: str,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Call Google. Every call only reads, so each one may be tried again."""

        refreshed = False
        attempt = 0
        while True:
            token = oauth.access_token()
            try:
                response: httpx.Response | None = self._send(method, path, token, params, json)
            except httpx.HTTPError:
                response = None
            if response is not None and response.status_code < 400:
                return _json_object(response)
            if response is not None and response.status_code == 401:
                if refreshed:
                    raise disconnected_error()
                refreshed = True
                oauth.refresh()
                continue
            if response is not None and response.status_code in {400, 410} and "syncToken" in (params or {}):
                # 410 is the documented answer. After a 400 the token is of no use either.
                raise SyncTokenExpired()
            limited = response is not None and is_quota_error(response)
            if response is not None and not limited and response.status_code < 500:
                raise map_calendar_error(response, scope=READ_SCOPE, what=what)
            wait = BACKOFF_START_SECONDS * 2.0**attempt
            if response is not None:
                wait = retry_after_seconds(response, wait)
            if attempt >= RETRIES or wait > LONGEST_WAIT_SECONDS:
                raise self._gave_up(limited=limited, wait=wait)
            _sleep(wait)
            attempt += 1

    def _send(
        self,
        method: str,
        path: str,
        token: str,
        params: dict[str, Any] | None,
        json: dict[str, Any] | None,
    ) -> httpx.Response:
        from app.connectors.google_calendar import CALENDAR_API_BASE

        with httpx.Client(timeout=self._timeout) as client:
            return client.request(
                method,
                f"{CALENDAR_API_BASE}{API_PATH}{path}",
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                json=json,
            )

    @staticmethod
    def _gave_up(*, limited: bool, wait: float) -> ApiError | RateLimitError:
        if not limited:
            return unavailable_error()
        if _in_job():
            pause = max(wait, JOB_PAUSE_SECONDS)
            return RateLimitError(
                "Google Calendar rate-limited the sync.",
                retry_at=runtime.now() + timedelta(seconds=pause),
            )
        return rate_limited_error(wait)


def _in_job() -> bool:
    try:
        job_context()
    except RuntimeError:
        return False
    return True


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise unavailable_error()
    return payload
