"""Google Calendar read endpoints: account, calendars, events, and free/busy."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field, create_model
from starlette.datastructures import QueryParams

from app.kit import PageOf, PageParams, endpoint_docs, get_connector_integration, store
from app.kit.errors import ApiError

from .client import CalendarClient
from .connection_test import connected_email, connected_time_zone
from .parse import CANCELLED, event_key, iso, parse_event, zone
from .resources import (
    ATTENDEE_PROPERTIES,
    CALENDAR,
    CALENDAR_PROPERTIES,
    EVENT,
    EVENT_PROPERTIES,
    RESOURCE_TYPES,
    SLUG,
)
from .stored import find_calendars, stored_calendars
from .times import free_between, merge, read_time

router = APIRouter()

MAX_FREE_BUSY_CALENDARS = 50  # Google's limit for one call

STORE_FRESHNESS = (
    "The answer is as fresh as the last sync, which runs every 5 minutes. Start one sooner with"
    " `POST /api/integrations/{id}/sync`."
)
GOOGLE_ERRORS = {
    "rate_limited": "Google asked to wait after retries.",
    "service_unavailable": "Google did not answer.",
    "integration_disconnected": "Google revoked access or rejected the grant.",
    "provider_scope_missing": "The connected account did not grant calendar.readonly.",
}
PAGING_ERROR = {"invalid_cursor": "A page cursor was not valid while the stored calendars were read."}
NO_RESOURCE = "The calendar resource is not available."
TIME_FORMAT = "An ISO 8601 time with an offset, or a date in the time zone of the main calendar."


def _model(name: str, properties: dict[str, Any], **special: Any) -> type[BaseModel]:
    """An answer model from the resource declaration, so the two always agree."""

    types: dict[str, Any] = {"string": str, "boolean": bool, "array": list[str]}
    fields: dict[str, Any] = {
        key: (
            special.get(key, types[item["type"]]),
            Field(description=item["description"], examples=item["examples"]),
        )
        for key, item in properties.items()
    }
    return create_model(name, **fields)


CalendarOut = _model("CalendarOut", CALENDAR_PROPERTIES)
CalendarAttendeeOut = _model("CalendarAttendeeOut", ATTENDEE_PROPERTIES)
CalendarEventOut = _model(
    "CalendarEventOut",
    EVENT_PROPERTIES,
    attendees=list[CalendarAttendeeOut],  # type: ignore[valid-type]
)


class CalendarAccountOut(BaseModel):
    email: str = Field(description="The address of the connected Google account.", examples=["ada@example.com"])
    timeZone: str = Field(
        description="The time zone of the main calendar. A date without a time is read in this zone.",
        examples=["America/Toronto"],
    )


class TimeSpanOut(BaseModel):
    start: str = Field(description="When the span starts, in UTC.", examples=["2026-01-05T14:00:00Z"])
    end: str = Field(description="When the span ends, in UTC.", examples=["2026-01-05T15:00:00Z"])


class CalendarBusyOut(BaseModel):
    calendar: str = Field(description="The calendar id.", examples=["ada@example.com"])
    busy: list[TimeSpanOut] = Field(
        description="When this calendar is busy, in order of time.",
        examples=[[{"start": "2026-01-05T14:00:00Z", "end": "2026-01-05T15:00:00Z"}]],
    )


class FreeBusyOut(BaseModel):
    start: str = Field(description="The start of the range, in UTC.", examples=["2026-01-05T13:00:00Z"])
    end: str = Field(description="The end of the range, in UTC.", examples=["2026-01-05T17:00:00Z"])
    calendars: list[CalendarBusyOut] = Field(
        description="The busy times of each calendar.",
        examples=[
            [
                {
                    "calendar": "ada@example.com",
                    "busy": [{"start": "2026-01-05T14:00:00Z", "end": "2026-01-05T15:00:00Z"}],
                }
            ]
        ],
    )
    free: list[TimeSpanOut] = Field(
        description="When every calendar is free at the same time, in order of time.",
        examples=[
            [
                {"start": "2026-01-05T13:00:00Z", "end": "2026-01-05T14:00:00Z"},
                {"start": "2026-01-05T15:00:00Z", "end": "2026-01-05T17:00:00Z"},
            ]
        ],
    )


CalendarId = Annotated[
    str,
    Path(
        description="The calendar id, its exact name, or `primary`. Percent-encode it: a `#` is sent as `%23`."
        " A name with a `/` does not work here, so send the id.",
        examples=["ada@example.com"],
    ),
]
EventId = Annotated[
    str, Path(description="The Google event id: `id` of an event.", examples=["5f1a2b_20260105T140000Z"])
]
LiveFlag = Annotated[
    bool, Query(description="When true, read the event from Google instead of the store.", examples=[False])
]
AfterFilter = Annotated[
    str | None,
    Query(description=f"Keep events that end after this. {TIME_FORMAT}", examples=["2026-01-05T00:00:00Z"]),
]
BeforeFilter = Annotated[
    str | None,
    Query(
        description=f"Keep events that start before this. {TIME_FORMAT} A date includes that whole day.",
        examples=["2026-01-09"],
    ),
]
CalendarFilter = Annotated[
    str | None,
    Query(
        description="Keep events of this calendar: its id, its exact name, or `primary`.",
        examples=["primary"],
    ),
]
AttendeeFilter = Annotated[
    str | None, Query(description="Keep events with this address as an attendee.", examples=["alan@example.com"])
]
StatusFilter = Annotated[
    Literal["confirmed", "tentative"] | None,
    Query(description="Keep events with this status. Cancelled events are not stored.", examples=["confirmed"]),
]
SeriesFilter = Annotated[
    str | None, Query(description="Keep the events of this repeating series.", examples=["5f1a2b"])
]
TextQuery = Annotated[
    str | None,
    Query(description="Search the title, description and location for these words.", examples=["planning"]),
]
RangeStart = Annotated[
    str, Query(description=f"The start of the range. {TIME_FORMAT}", examples=["2026-01-05T13:00:00Z"])
]
RangeEnd = Annotated[
    str,
    Query(
        description=f"The end of the range. {TIME_FORMAT} A date includes that whole day.",
        examples=["2026-01-05T17:00:00Z"],
    ),
]
BusyCalendars = Annotated[
    str,
    Query(
        description="The calendars to check, separated by commas: ids, `primary`, or the address of a person who"
        f" shares free/busy times with the account. At most {MAX_FREE_BUSY_CALENDARS}.",
        examples=["primary,alan@example.com"],
    ),
]
MinMinutes = Annotated[
    int,
    Query(ge=1, le=1440, description="Leave out free times shorter than this many minutes.", examples=[30]),
]


def _page_data(page: Any) -> dict[str, Any]:
    return {"items": [item["data"] for item in page["items"]], "next_cursor": page["next_cursor"]}


def _known_calendar(calendars: list[dict[str, Any]], wanted: str) -> dict[str, Any]:
    found = _one_calendar(calendars, wanted)
    if found is None:
        raise ApiError(
            "not_found",
            f"No calendar has the id or name {wanted}.",
            hint="Get the ids from the calendar list of this integration.",
        )
    return found


def _one_calendar(calendars: list[dict[str, Any]], wanted: str) -> dict[str, Any] | None:
    found = find_calendars(calendars, wanted)
    if len(found) > 1:
        raise ApiError(
            "invalid_request",
            f"{len(found)} calendars have the name {wanted}.",
            hint="Send the id of the one you mean.",
            details={"calendar_ids": [calendar["id"] for calendar in found]},
        )
    return found[0] if found else None


def _home_zone(calendars: list[dict[str, Any]]) -> str:
    """The zone of the main calendar. Until the first sync, the one the connection test read."""

    primary = find_calendars(calendars, "primary")
    return str(primary[0]["timeZone"]) if primary else connected_time_zone() or "UTC"


def _refuse_nul(*values: str | None) -> None:
    if any(value is not None and "\x00" in value for value in values):
        raise ApiError("invalid_request", "A value holds a NUL character.", hint="Remove it, then try again.")


@router.get(
    "/account",
    **endpoint_docs(
        summary="Read the connected Google account",
        what="Returns the address of the connected account and the time zone of its main calendar.",
        when="Use it to confirm which account this integration holds. Google is not called.",
        side_effects="None. It only reads what is stored here.",
        errors={"not_found": NO_RESOURCE, **PAGING_ERROR},
        response=CalendarAccountOut,
    ),
)
def read_account(request: Request) -> dict[str, str]:
    calendars = stored_calendars(get_connector_integration(request).id)
    return {"email": connected_email(), "timeZone": _home_zone(calendars)}


@router.get(
    "/calendars",
    **endpoint_docs(
        summary="List the calendars",
        what="Returns every calendar in the account's list, by name. `synced` tells whether its events are"
        " stored here.",
        when="Use it to get calendar ids. " + STORE_FRESHNESS,
        side_effects="None. It only reads what is stored here.",
        errors={
            "invalid_limit": "limit is not from 1 to 500.",
            "invalid_cursor": "cursor is not one that this list returned.",
            "not_found": NO_RESOURCE,
        },
        response=PageOf[CalendarOut],  # type: ignore[valid-type]
    ),
)
def list_calendars(request: Request, page: PageParams) -> dict[str, Any]:
    integration = get_connector_integration(request)
    return _page_data(
        store.list_records(integration.id, SLUG, CALENDAR, store.RecordQuery(sort="name"), page)
    )


@router.get(
    "/events",
    **endpoint_docs(
        summary="List stored events",
        what="Returns stored events in order of start time. Every event of a repeating series is an item of its"
        " own. `after` and `before` together keep the events that touch that range, also those that began"
        " earlier.",
        when="Use it to see what is planned. Only events inside the days chosen on the form are stored. "
        + STORE_FRESHNESS,
        side_effects="None. It only reads what is stored here.",
        errors={
            "invalid_request": "A parameter is unknown, a time has no time zone, several calendars have the name you sent,"
            " or `q` is empty.",
            "invalid_limit": "limit is not from 1 to 500.",
            "invalid_cursor": "cursor is not one that this list returned.",
            "not_found": "No calendar has this id or name.",
        },
        response=PageOf[CalendarEventOut],  # type: ignore[valid-type]
    ),
)
def list_events(
    request: Request,
    page: PageParams,
    after: AfterFilter = None,
    before: BeforeFilter = None,
    calendar: CalendarFilter = None,
    attendee: AttendeeFilter = None,
    status: StatusFilter = None,
    recurring_event_id: SeriesFilter = None,
    q: TextQuery = None,
) -> dict[str, Any]:
    integration = get_connector_integration(request)
    _refuse_unknown(request)
    _refuse_nul(*request.query_params.values())
    calendars = stored_calendars(integration.id)
    where = zone(_home_zone(calendars))
    wanted: list[tuple[str, str]] = [("sort", "start")]
    if after is not None:
        wanted.append(("end[gt]", iso(read_time(after, name="after", where=where))))
    if before is not None:
        wanted.append(("start[lt]", iso(read_time(before, name="before", where=where, end_of_day=True))))
    if calendar is not None:
        wanted.append(("calendarId", _known_calendar(calendars, calendar)["id"]))
    if attendee is not None:
        wanted.append(("attendeeEmails[contains]", attendee.strip().lower()))
    if status is not None:
        wanted.append(("status", status))
    if recurring_event_id is not None:
        wanted.append(("recurringEventId", recurring_event_id))
    if q is not None:
        wanted.append(("q", q))
    resource = next(item for item in RESOURCE_TYPES if item.name == EVENT)
    query = store.parse_record_query(QueryParams(wanted), resource)
    return _page_data(store.list_records(integration.id, SLUG, EVENT, query, page))


def _refuse_unknown(request: Request) -> None:
    """A misspelt filter must not quietly return every event."""

    known = {
        "limit",
        "cursor",
        "after",
        "before",
        "calendar",
        "attendee",
        "status",
        "recurring_event_id",
        "q",
    }
    for name in request.query_params:
        if name not in known:
            raise ApiError(
                "invalid_request", f"Unknown query parameter {name}.", details={"allowed": sorted(known)}
            )


@router.get(
    "/calendars/{calendar_id}/events/{event_id}",
    **endpoint_docs(
        summary="Read one event",
        what="Returns one stored event. `live=true` reads it from Google.",
        when="Use the store by default. Send `live=true` when the stored copy may be out of date, for an event"
        " outside the stored days, or with a `recurringEventId` to read the rule of a series. "
        + STORE_FRESHNESS,
        side_effects="None. A live read calls Google and does not write the store.",
        errors={
            "not_found": "No calendar has this id or name, no such event is stored, or on a live read Google has"
            " no such event or it was cancelled.",
            "invalid_request": "Several calendars have the name you sent.",
            **PAGING_ERROR,
            **GOOGLE_ERRORS,
        },
        response=CalendarEventOut,
    ),
)
def read_event(
    request: Request, calendar_id: CalendarId, event_id: EventId, live: LiveFlag = False
) -> dict[str, Any]:
    _refuse_nul(event_id)
    integration = get_connector_integration(request)
    calendar = _known_calendar(stored_calendars(integration.id), calendar_id)
    if live:
        return _live_event(calendar, event_id)
    try:
        record = store.get_record(integration.id, SLUG, EVENT, event_key(calendar["id"], event_id))
    except ApiError as exc:
        if exc.code != "not_found":
            raise
        raise ApiError(
            "not_found",
            f"No event {event_id} is stored for this calendar.",
            hint="Send live=true to read it from Google. Only events inside the days chosen on the form are stored.",
        ) from exc
    data: dict[str, Any] = record["data"]
    return data


def _live_event(calendar: dict[str, Any], event_id: str) -> dict[str, Any]:
    raw = CalendarClient().get_event(calendar["id"], event_id)
    parsed = None
    if raw.get("status") != CANCELLED:
        parsed = parse_event(raw, calendar_id=calendar["id"], time_zone=calendar["timeZone"])
    if parsed is None:
        raise ApiError("not_found", f"The event {event_id} was cancelled.", hint="Look for another event.")
    return parsed


@router.get(
    "/free-busy",
    **endpoint_docs(
        summary="Find busy and free times",
        what="Asks Google when each calendar is busy between `start` and `end`, and works out when all of them are"
        " free. Titles and guests are not included. Events marked as free do not count.",
        when="Use it to find a time to meet. The answer is current because Google is called, and it covers people"
        " whose calendars are not stored here. It knows nothing about working hours, so choose a range that"
        " makes sense.",
        side_effects="None. It only reads Google.",
        errors={
            "invalid_request": "`end` is not after `start`, a time has no time zone, there are too many calendars or two"
            " with the name you sent,"
            " or Google refused the range because it is too long.",
            "not_found": "Google cannot show the free/busy times of one of the calendars. The message names it.",
            **PAGING_ERROR,
            **GOOGLE_ERRORS,
        },
        response=FreeBusyOut,
    ),
)
def read_free_busy(
    request: Request,
    start: RangeStart,
    end: RangeEnd,
    calendars: BusyCalendars = "primary",
    min_minutes: MinMinutes = 15,
) -> dict[str, Any]:
    known = stored_calendars(get_connector_integration(request).id)
    where = zone(_home_zone(known))
    opens = read_time(start, name="start", where=where)
    closes = read_time(end, name="end", where=where, end_of_day=True)
    if closes <= opens:
        raise ApiError("invalid_request", "end must be after start.")
    wanted = _busy_calendar_ids(known, calendars)
    answer = CalendarClient().free_busy(wanted, time_min=iso(opens), time_max=iso(closes))
    spans = {calendar_id: _busy_spans(answer, calendar_id) for calendar_id in wanted}
    everyone = merge([span for each in spans.values() for span in each])
    free = free_between(opens, closes, everyone, at_least=timedelta(minutes=min_minutes))
    return {
        "start": iso(opens),
        "end": iso(closes),
        "calendars": [{"calendar": key, "busy": _spans_out(value)} for key, value in spans.items()],
        "free": _spans_out(free),
    }


def _busy_calendar_ids(known: list[dict[str, Any]], text: str) -> list[str]:
    named = [part.strip() for part in text.split(",") if part.strip()]
    ids: dict[str, None] = {}
    for name in named:
        found = _one_calendar(known, name)
        ids[found["id"] if found else name] = None
    if not 1 <= len(ids) <= MAX_FREE_BUSY_CALENDARS:
        raise ApiError("invalid_request", f"calendars must name 1 to {MAX_FREE_BUSY_CALENDARS} calendars.")
    return list(ids)


def _busy_spans(answer: dict[str, Any], calendar_id: str) -> list[tuple[datetime, datetime]]:
    """The busy times of one calendar. A calendar Google could not read must not look free."""

    found = answer.get(calendar_id)
    problems = found.get("errors") if isinstance(found, dict) else [{"reason": "notFound"}]
    if problems:
        if any(problem.get("reason") != "notFound" for problem in problems):
            raise ApiError(
                "service_unavailable",
                f"Google could not read the free/busy times of {calendar_id}.",
                hint="Wait, then send the call again.",
            )
        raise ApiError(
            "not_found",
            f"Google cannot show the free/busy times of {calendar_id}.",
            hint="Check the address, and that the calendar is shared with the connected account.",
        )
    return merge(
        [
            (_utc(span["start"]), _utc(span["end"]))
            for span in (found or {}).get("busy") or []
        ]
    )


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def _spans_out(spans: list[tuple[datetime, datetime]]) -> list[dict[str, str]]:
    return [{"start": iso(start), "end": iso(end)} for start, end in spans]
