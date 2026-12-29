"""Copy the chosen calendars and their events into the record store, and keep them up to date.

Each calendar has its own state in the saved position. A calendar is read in full, inside the time
range of the form, when it is new, when its sync token has expired, and once a day, so that the
range moves forward and repeating events keep appearing. Between those reads only changes are
fetched with the sync token.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from itertools import batched
from typing import Any

from app.kit import jobs as kit_jobs
from app.kit import runtime, store
from app.kit.errors import ApiError

from .client import CalendarClient, SyncTokenExpired
from .form import chosen_calendars, window_days
from .parse import CANCELLED, event_key, iso, parse_calendar, parse_event, provider_updated_at, start_of_day
from .resources import CALENDAR, EVENT
from .stored import find_calendars, stored_calendars, stored_event_keys, stored_events

MISSING_FIELD = "calendars"
MISSING_MESSAGE = "Some calendars in the settings were not found."
# These concern the whole account, so the other calendars would fail in the same way.
ACCOUNT_ERRORS = frozenset({"integration_disconnected", "integration_not_ready", "provider_scope_missing"})
DELETE_BATCH = 5000  # Postgres takes at most 65,535 values in one statement
REFUSED_FIELD = "calendar_access"
REFUSED_MESSAGE = "Google refused to show the events of some calendars."
REFUSED_HINT = "Their stored events are not up to date. Check that they are shared with the connected account: "


def run_backfill(payload: dict[str, Any]) -> dict[str, Any]:
    """Read every chosen calendar again from the start."""

    del payload
    return _Sync(full=True).run()


def run_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """Fetch what changed since the last sync."""

    del payload
    return _Sync(full=False).run()


def missing_hint(missing: list[str]) -> str:
    return "Use the calendar ID or the exact name. Not found: " + ", ".join(missing)


def match_calendars(
    calendars: list[dict[str, Any]], wanted: list[str]
) -> tuple[set[str], list[str]]:
    """Return the ids of the calendars to sync, and the form lines that match none."""

    if not wanted:
        return {calendar["id"] for calendar in calendars}, []
    found = {line: find_calendars(calendars, line) for line in wanted}
    ids = {calendar["id"] for matches in found.values() for calendar in matches}
    return ids, [line for line, matches in found.items() if not matches]


class _Sync:
    """One run for one integration."""

    def __init__(self, *, full: bool) -> None:
        context = kit_jobs.job_context()
        self.full = full
        self.settings = dict(context.settings)
        self.integration_id = context.integration_id
        self.client = CalendarClient()
        self.today = runtime.now().astimezone(timezone.utc).date()
        saved = kit_jobs.get_position(EVENT)
        self.position: dict[str, Any] = dict(saved) if isinstance(saved, dict) else {}
        self.states: dict[str, dict[str, Any]] = dict(self.position.get("calendars") or {})

    def run(self) -> dict[str, Any]:
        calendars = self._sync_calendars()
        for calendar_id in self._calendars_to_forget(calendars):
            self.states.pop(calendar_id, None)
            self._commit(deletes=self._stored(calendar_id))
        refused: list[str] = []
        failure: ApiError | None = None
        for calendar in calendars:
            # One calendar that cannot be read must not stop the others.
            try:
                self._sync_events(calendar)
            except ApiError as exc:
                if exc.code in ACCOUNT_ERRORS:
                    raise
                if exc.code != "not_found":
                    failure = failure or exc
                    continue
                refused.append(calendar["name"] or calendar["id"])
                if self.full:
                    self._keep(calendar["id"])
        if failure is not None:
            raise failure
        self._warn(REFUSED_FIELD, REFUSED_MESSAGE, REFUSED_HINT + ", ".join(refused) if refused else "")
        return {"ok": True, "calendars": len(calendars), "refused": len(refused)}

    def _sync_calendars(self) -> list[dict[str, Any]]:
        """Store the calendar list. Return the calendars whose events are wanted."""

        listed = [parse_calendar(raw, synced=False) for raw in self.client.list_calendars()]
        wanted, missing = match_calendars(listed, chosen_calendars(self.settings))
        for calendar in listed:
            calendar["synced"] = calendar["id"] in wanted
        store.upsert_many(
            self.integration_id,
            CALENDAR,
            [{"external_id": calendar["id"], "data": calendar} for calendar in listed],
        )
        kept = {calendar["id"] for calendar in listed}
        gone = [item["id"] for item in stored_calendars(self.integration_id) if item["id"] not in kept]
        store.soft_delete_many(self.integration_id, CALENDAR, gone)
        self._warn(MISSING_FIELD, MISSING_MESSAGE, missing_hint(missing) if missing else "")
        return [calendar for calendar in listed if calendar["synced"]]

    def _calendars_to_forget(self, calendars: list[dict[str, Any]]) -> list[str]:
        kept = {calendar["id"] for calendar in calendars}
        return [calendar_id for calendar_id in self.states if calendar_id not in kept]

    def _sync_events(self, calendar: dict[str, Any]) -> None:
        state = self.states.get(calendar["id"]) or {}
        window = self._window(state)
        settled = {**window, "time_zone": calendar["timeZone"]}
        up_to_date = bool(state.get("sync_token")) and all(
            state.get(key) == value for key, value in settled.items()
        )
        if up_to_date and not self.full:
            try:
                self._read_changes(calendar, state)
                return
            except SyncTokenExpired:
                pass
        self._read_all(calendar, settled)

    def _window(self, state: dict[str, Any]) -> dict[str, Any]:
        """The days to store. The end moves forward every day.

        The first day stays, because an event that only became old was not deleted at Google and
        must not look deleted here. A full resync, or a change of the form, sets it again.
        """

        past, future = window_days(self.settings)
        first = self.today - timedelta(days=past)
        if not self.full and state.get("past_days") == past:
            first = date.fromisoformat(state["first_day"])
        return {
            "past_days": past,
            "first_day": first.isoformat(),
            "last_day": (self.today + timedelta(days=future)).isoformat(),
        }

    def _read_all(self, calendar: dict[str, Any], settled: dict[str, Any]) -> None:
        """Read the whole time range, then remove stored events that were not in it."""

        calendar_id = calendar["id"]
        opens, closes = _bounds(settled)
        # Known from the first page on, so its events are removed if the calendar is dropped later.
        # Without a token, so a run that stops early is followed by another full read.
        self.states[calendar_id] = {**self.states.get(calendar_id, {}), "sync_token": ""}
        seen: set[str] = set()
        page_token: str | None = None
        while True:
            page = self.client.list_events(
                calendar_id, time_min=iso(opens), time_max=iso(closes), page_token=page_token
            )
            upserts, _cancelled = self._sort_page(page, calendar, opens, closes)
            seen.update(item["external_id"] for item in upserts)
            page_token = page.get("nextPageToken")
            if page_token:
                self._commit(upserts=upserts)
                continue
            # The token is saved with the last page, so a run that stops early reads it all again.
            self.states[calendar_id] = {**settled, "sync_token": _sync_token(page)}
            self._commit(upserts=upserts, deletes=self._stored(calendar_id) - seen)
            return

    def _read_changes(self, calendar: dict[str, Any], state: dict[str, Any]) -> None:
        """Apply the changes since the sync token."""

        calendar_id = calendar["id"]
        opens, closes = _bounds(state)
        page_token: str | None = None
        while True:
            page = self.client.list_events(calendar_id, sync_token=state["sync_token"], page_token=page_token)
            upserts, gone = self._sort_page(page, calendar, opens, closes)
            deletes = {event_key(calendar_id, event_id) for event_id in gone}
            deletes |= self._replaced(calendar_id, page)
            deletes -= {item["external_id"] for item in upserts}
            page_token = page.get("nextPageToken")
            if not page_token:
                self.states[calendar_id] = {**state, "sync_token": _sync_token(page)}
            self._commit(upserts=upserts, deletes=deletes)
            if not page_token:
                return

    def _sort_page(
        self, page: dict[str, Any], calendar: dict[str, Any], opens: datetime, closes: datetime
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Split a page into events to store and ids of events that are cancelled or out of range."""

        upserts: dict[str, dict[str, Any]] = {}
        gone: list[str] = []
        for raw in page.get("items") or []:
            event_id = str(raw.get("id") or "")
            if not event_id:
                continue
            parsed = None
            if raw.get("status") != CANCELLED:
                parsed = parse_event(raw, calendar_id=calendar["id"], time_zone=calendar["timeZone"])
            if parsed is None or not _in_range(parsed, opens, closes):
                gone.append(event_id)
                continue
            key = event_key(calendar["id"], event_id)
            upserts[key] = {
                "external_id": key,
                "data": parsed,
                "provider_updated_at": provider_updated_at(raw),
            }
        return list(upserts.values()), gone

    def _replaced(self, calendar_id: str, page: dict[str, Any]) -> set[str]:
        """Stored events that a change made wrong without naming them.

        A single event that became a series is still stored under the id of the series. A series
        that was cancelled, or became a single event, still has its separate events stored.
        """

        series = {str(raw["recurringEventId"]) for raw in page.get("items") or [] if raw.get("recurringEventId")}
        singles = [
            str(raw["id"])
            for raw in page.get("items") or []
            if raw.get("id") and not raw.get("recurringEventId")
        ]
        found = {event_key(calendar_id, series_id) for series_id in series}
        if singles:
            found |= stored_event_keys(
                self.integration_id,
                store.Filter("calendarId", "eq", calendar_id),
                store.Filter("recurringEventId", "in", ",".join(singles)),
            )
        return found

    def _stored(self, calendar_id: str) -> set[str]:
        return stored_event_keys(self.integration_id, store.Filter("calendarId", "eq", calendar_id))

    def _keep(self, calendar_id: str) -> None:
        """Write the stored events of a calendar again as they are.

        After a full run the core deletes every record the run did not write, and a refusal is not
        a deletion.
        """

        kept = stored_events(self.integration_id, store.Filter("calendarId", "eq", calendar_id))
        for batch in batched(kept, 500):
            store.upsert_many(
                self.integration_id,
                EVENT,
                [
                    {
                        "external_id": item["external_id"],
                        "data": item["data"],
                        "provider_updated_at": _moment(item["provider_updated_at"]),
                    }
                    for item in batch
                ],
            )

    def _commit(
        self, *, upserts: list[dict[str, Any]] | None = None, deletes: Iterable[str] = ()
    ) -> None:
        """Save records and the position together. A very long list of deletes goes ahead in batches."""

        batches = [list(batch) for batch in batched(sorted(deletes), DELETE_BATCH)]
        for batch in batches[:-1]:
            store.soft_delete_many(self.integration_id, EVENT, batch)
        self.position["calendars"] = self.states
        kit_jobs.commit_progress(
            self.position, resource=EVENT, upserts=upserts, deletes=batches[-1] if batches else None
        )

    def _warn(self, field: str, message: str, hint: str) -> None:
        if hint:
            runtime.note_warning(self.integration_id, field=field, message=message, hint=hint)
        else:
            runtime.clear_warning(self.integration_id, field=field, message=message)


def _bounds(window: dict[str, Any]) -> tuple[datetime, datetime]:
    first = date.fromisoformat(window["first_day"])
    last = date.fromisoformat(window["last_day"])
    return start_of_day(first, timezone.utc), start_of_day(last + timedelta(days=1), timezone.utc)


def _in_range(event: dict[str, Any], opens: datetime, closes: datetime) -> bool:
    """Google's own rule: the event ends after the range opens and starts before it closes."""

    return datetime.fromisoformat(event["end"]) > opens and datetime.fromisoformat(event["start"]) < closes


def _moment(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _sync_token(page: dict[str, Any]) -> str:
    # Without a token the next sync reads the calendar in full.
    return str(page.get("nextSyncToken") or "")
