from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from key_auth import bearer

from google_calendar.helpers import EMAIL, TEAM, Account, all_day, on, timed


@pytest.fixture
def week(account: Account, google: Any) -> Account:
    """A week with one event of each kind."""

    guests = [
        {"email": "Alan@Example.com", "displayName": "Alan Turing", "responseStatus": "accepted", "optional": True},
        {"email": EMAIL, "self": True, "organizer": True, "responseStatus": "tentative"},
    ]
    google.calendar.put(
        EMAIL,
        on(
            "planning",
            "2026-01-05",
            "Planning",
            description="Next release",
            location="Room 1",
            attendees=guests,
            organizer={"email": "ADA@example.com"},
            hangoutLink="https://meet.example.com/abc",
            htmlLink="https://calendar.example.com/1",
        ),
    )
    google.calendar.put(EMAIL, timed("night", "2026-01-05T23:00:00-05:00", "2026-01-06T01:00:00-05:00", "Night"))
    google.calendar.put(EMAIL, all_day("trip", "2026-01-07", "2026-01-09", transparency="transparent"))
    google.calendar.put(TEAM, on("standup", "2026-01-06", "Standup", status="tentative"))
    return account.connect()


def test_every_detail_of_an_event_is_kept(week: Account) -> None:
    event = week.event("planning", "primary")
    assert event == {
        "id": "planning",
        "calendarId": EMAIL,
        "status": "confirmed",
        "title": "Planning",
        "description": "Next release",
        "location": "Room 1",
        "start": "2026-01-05T09:00:00-05:00",
        "end": "2026-01-05T10:00:00-05:00",
        "allDay": False,
        "startDate": "",
        "endDate": "",
        "timeZone": "America/Toronto",
        "recurringEventId": "",
        "originalStart": "",
        "recurrence": [],
        "organizerEmail": "ada@example.com",
        "attendees": [
            {
                "email": "alan@example.com",
                "name": "Alan Turing",
                "response": "accepted",
                "organizer": False,
                "optional": True,
                "resource": False,
                "self": False,
            },
            {
                "email": EMAIL,
                "name": "",
                "response": "tentative",
                "organizer": True,
                "optional": False,
                "resource": False,
                "self": True,
            },
        ],
        "attendeeEmails": ["alan@example.com", EMAIL],
        "myResponse": "tentative",
        "busy": True,
        "visibility": "default",
        "eventType": "default",
        "meetingUrl": "https://meet.example.com/abc",
        "url": "https://calendar.example.com/1",
        "createdAt": "",
        "updatedAt": "2026-01-02T03:04:05.000Z",
    }
    assert week.event("trip")["busy"] is False


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, ["Planning", "Night", "Standup", "trip"]),
        ({"calendar": "Team"}, ["Standup"]),
        ({"calendar": TEAM}, ["Standup"]),
        ({"calendar": "primary"}, ["Planning", "Night", "trip"]),
        ({"attendee": " ALAN@example.com"}, ["Planning"]),
        ({"attendee": "alan"}, []),
        ({"status": "tentative"}, ["Standup"]),
        ({"q": "release"}, ["Planning"]),
        ({"q": "room"}, ["Planning"]),
        # A date is a day in Toronto, and an event that began earlier still counts.
        ({"after": "2026-01-06", "before": "2026-01-06"}, ["Night", "Standup"]),
        ({"after": "2026-01-08", "before": "2026-01-08"}, ["trip"]),
        ({"after": "2026-01-09"}, []),
        # The ends of a range do not touch an event that starts or stops exactly there.
        ({"after": "2026-01-05T15:00:00Z", "before": "2026-01-06T04:00:00Z"}, []),
        ({"after": "2026-01-05T14:59:59Z", "before": "2026-01-06T04:00:01Z"}, ["Planning", "Night"]),
        ({"after": "2026-01-05T09:30:00-05:00", "before": "2026-01-05T09:31:00-05:00"}, ["Planning"]),
    ],
)
def test_filters(week: Account, params: dict[str, str], expected: list[str]) -> None:
    assert week.titles(**params) == expected


def test_pages_follow_each_other(week: Account) -> None:
    titles: list[str] = []
    cursor: dict[str, str] = {}
    for _page in range(4):
        page = week.read("/events", limit=1, **cursor)
        titles += [event["title"] for event in page["items"]]
        cursor = {"cursor": page["next_cursor"]}
    assert titles == ["Planning", "Night", "Standup", "trip"]
    assert cursor == {"cursor": None}

    first = week.read("/calendars", limit=1)
    second = week.read("/calendars", limit=1, cursor=first["next_cursor"])
    assert [first["items"][0]["name"], second["items"][0]["name"]] == ["Ada Lovelace", "Team"]
    assert second["next_cursor"] is None


@pytest.mark.parametrize(
    ("params", "status", "code", "text"),
    [
        ({"calender": "primary"}, 400, "invalid_request", "calender"),
        ({"calendar": "Nobody"}, 404, "not_found", "Nobody"),
        ({"after": "2026-01-05T09:00:00"}, 400, "invalid_request", "after must include a time zone"),
        ({"before": "soon"}, 400, "invalid_request", "before must be"),
        ({"before": "9999-12-31"}, 400, "invalid_request", "before must be"),
        ({"status": "cancelled"}, 422, "validation_failed", ""),
        ({"q": " "}, 400, "invalid_request", "q must not be empty"),
        ({"q": "a\x00b"}, 400, "invalid_request", "NUL"),
        ({"attendee": "a\x00b"}, 400, "invalid_request", "NUL"),
        ({"limit": 0}, 400, "invalid_limit", ""),
        ({"cursor": "x"}, 400, "invalid_cursor", ""),
    ],
)
def test_wrong_filters_are_refused(
    week: Account, params: dict[str, Any], status: int, code: str, text: str
) -> None:
    error = week.refused("/events", status, **params)
    assert error["code"] == code
    assert text in error["message"]


def test_a_live_read_shows_what_google_has_now(week: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("planning", "2026-01-05", "Renamed"))
    assert week.event("planning")["title"] == "Planning"
    assert week.event("planning", live=True)["title"] == "Renamed"
    assert week.event("planning")["title"] == "Planning", "a live read does not change the store"

    google.calendar.put(EMAIL, on("series", "2026-01-05", recurrence=["RRULE:FREQ=DAILY"]))
    assert week.event("series", live=True)["recurrence"] == ["RRULE:FREQ=DAILY"]

    google.calendar.cancel(EMAIL, "planning")
    path = f"/calendars/{EMAIL}/events"
    assert "was cancelled" in week.refused(f"{path}/planning", 404, live=True)["message"]
    google.calendar.cancel(EMAIL, "series", keep_details=True)
    assert "was cancelled" in week.refused(f"{path}/series", 404, live=True)["message"]
    missing = week.refused(f"{path}/unknown", 404)
    assert missing["code"] == "not_found"
    assert "unknown" in missing["message"] and "live=true" in missing["hint"]
    assert week.refused(f"{path}/unknown", 404, live=True)["code"] == "not_found"
    assert week.refused("/calendars/nobody/events/planning", 404)["code"] == "not_found"
    assert week.refused(f"{path}/a%00b", 400)["code"] == "invalid_request"


def _busy(*spans: tuple[str, str]) -> dict[str, Any]:
    return {"busy": [{"start": start, "end": end} for start, end in spans]}


def test_a_busy_time_before_the_range_does_not_widen_it() -> None:
    from app.connectors.google_calendar.times import free_between

    nine = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)
    hour = timedelta(hours=1)
    early = (nine - 3 * hour, nine - 2 * hour)
    assert free_between(nine, nine + hour, [early], at_least=hour) == [(nine, nine + hour)]


def test_free_busy_finds_when_everyone_is_free(week: Account, google: Any) -> None:
    google.calendar.busy = {
        EMAIL: _busy(("2026-01-05T14:00:00Z", "2026-01-05T15:00:00Z")),
        "alan@example.com": _busy(
            ("2026-01-05T14:30:00Z", "2026-01-05T16:00:00Z"), ("2026-01-05T16:20:00Z", "2026-01-05T17:00:00Z")
        ),
    }
    answer = week.read(
        "/free-busy",
        start="2026-01-05T08:00:00-05:00",
        end="2026-01-05T13:00:00-05:00",
        calendars="primary, alan@example.com,ada@example.com",
        min_minutes=30,
    )
    assert answer == {
        "start": "2026-01-05T13:00:00Z",
        "end": "2026-01-05T18:00:00Z",
        "calendars": [
            {"calendar": EMAIL, "busy": [{"start": "2026-01-05T14:00:00Z", "end": "2026-01-05T15:00:00Z"}]},
            {
                "calendar": "alan@example.com",
                "busy": [
                    {"start": "2026-01-05T14:30:00Z", "end": "2026-01-05T16:00:00Z"},
                    {"start": "2026-01-05T16:20:00Z", "end": "2026-01-05T17:00:00Z"},
                ],
            },
        ],
        "free": [
            {"start": "2026-01-05T13:00:00Z", "end": "2026-01-05T14:00:00Z"},
            {"start": "2026-01-05T17:00:00Z", "end": "2026-01-05T18:00:00Z"},
        ],
    }


def test_free_busy_reads_dates_in_the_zone_of_the_account(week: Account, google: Any) -> None:
    google.calendar.busy = {EMAIL: _busy()}
    answer = week.read("/free-busy", start="2026-01-05", end="2026-01-05")
    day = {"start": "2026-01-05T05:00:00Z", "end": "2026-01-06T05:00:00Z"}
    assert answer["free"] == [day]
    sent = google.calendar.bodies[-1]
    assert (sent["timeMin"], sent["timeMax"], sent["items"]) == (day["start"], day["end"], [{"id": EMAIL}])


def test_free_busy_never_calls_an_unknown_calendar_free(week: Account, google: Any) -> None:
    google.calendar.busy = {
        EMAIL: _busy(),
        "slow@example.com": {"errors": [{"reason": "internalError"}], "busy": []},
    }
    window = {"start": "2026-01-05", "end": "2026-01-05"}
    error = week.refused("/free-busy", 404, calendars="primary,eve@example.com", **window)
    assert "eve@example.com" in error["message"]
    error = week.refused("/free-busy", 503, calendars="slow@example.com", **window)
    assert "slow@example.com" in error["message"]


@pytest.mark.parametrize(
    ("params", "text"),
    [
        ({"start": "2026-01-06", "end": "2026-01-05"}, "end must be after start"),
        ({"start": "2026-01-05T10:00:00Z", "end": "2026-01-05T10:00:00Z"}, "end must be after start"),
        ({"start": "2026-01-05", "end": "2026-01-05", "calendars": ","}, "calendars must name 1 to 50"),
        (
            {"start": "2026-01-05", "end": "2026-01-05", "calendars": ",".join(f"p{n}@example.com" for n in range(51))},
            "calendars must name 1 to 50",
        ),
        ({"start": "2026-01-05", "end": "2026-12-05"}, "timeRangeTooLong"),
    ],
)
def test_free_busy_refuses_a_range_or_list_that_is_wrong(
    week: Account, google: Any, params: dict[str, str], text: str
) -> None:
    google.calendar.fail("/freeBusy", 400, "timeRangeTooLong") if text == "timeRangeTooLong" else None
    assert text in week.refused("/free-busy", 400, **params)["message"]


def test_google_failures_become_clear_errors(week: Account, google: Any, waits: list[float]) -> None:
    google.calendar.busy = {EMAIL: _busy()}
    window = {"start": "2026-01-05", "end": "2026-01-05"}

    google.calendar.fail("/freeBusy", 503, "backendError", times=2)
    google.calendar.fail("/freeBusy", 429, "rateLimitExceeded", retry_after="3")
    week.read("/free-busy", **window)
    assert waits == [1.0, 2.0, 3.0]

    google.calendar.fail("/freeBusy", 500, "backendError", times=4)
    assert week.refused("/free-busy", 503, **window)["code"] == "service_unavailable"

    waits.clear()
    google.calendar.fail("/freeBusy", 403, "userRateLimitExceeded", retry_after="40")
    limited = week.call("/free-busy", **window)
    assert (limited.status_code, limited.headers["Retry-After"]) == (429, "40")
    assert waits == [], "a caller does not wait for 40 seconds"

    google.calendar.fail("/freeBusy", 403, "insufficientPermissions")
    error = week.refused("/free-busy", 403, **window)
    assert error["code"] == "provider_scope_missing"
    assert error["details"]["missing_scope"].endswith("/auth/calendar.readonly")


def test_a_rejected_token_is_refreshed_once(week: Account, google: Any) -> None:
    google.calendar.busy = {EMAIL: _busy()}
    window = {"start": "2026-01-05", "end": "2026-01-05"}
    refreshes = google.token_calls
    google.calendar.fail("/freeBusy", 401, "authError")
    week.read("/free-busy", **window)
    assert google.token_calls == refreshes + 1

    google.calendar.fail("/freeBusy", 401, "authError", times=2)
    assert week.refused("/free-busy", 409, **window)["code"] == "integration_disconnected"

    google.calendar.failures.clear()
    google.calendar.fail("/freeBusy", 401, "authError")
    google.refresh_invalid_grant = True
    assert week.refused("/free-busy", 409, **window)["code"] == "integration_disconnected"
    assert week.detail()["status"] == "disconnected"


def test_no_answer_from_google_is_not_an_internal_error(
    week: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors import google_calendar
    from conftest import free_port

    monkeypatch.setattr(google_calendar, "CALENDAR_API_BASE", f"http://127.0.0.1:{free_port()}")
    error = week.refused("/free-busy", 503, start="2026-01-05", end="2026-01-05")
    assert error["message"] == "Google Calendar did not answer."


def test_a_key_needs_read_access(week: Account) -> None:
    path = f"/google-calendar-integration/{week.id}/events"
    assert week.api.anonymous.get(path).status_code == 401
    other = bearer(week.api.create_key("all", ("manage",)))
    assert week.api.anonymous.get(path, headers=other).status_code == 403


def test_free_time_has_no_gaps_or_overlaps() -> None:
    from app.connectors.google_calendar.times import free_between, merge

    noon = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)

    def span(first: int, last: int) -> tuple[datetime, datetime]:
        return noon + timedelta(minutes=first), noon + timedelta(minutes=last)

    busy = merge([span(50, 70), span(-30, 10), span(20, 40), span(25, 30), span(40, 45)])
    assert busy == [span(-30, 10), span(20, 45), span(50, 70)]
    opens, closes = span(0, 60)
    assert free_between(opens, closes, busy, at_least=timedelta(minutes=5)) == [span(10, 20), span(45, 50)]
    assert free_between(opens, closes, busy, at_least=timedelta(minutes=6)) == [span(10, 20)]
    assert free_between(opens, closes, [], at_least=timedelta(0)) == [span(0, 60)]
    assert free_between(opens, closes, [span(-5, 90)], at_least=timedelta(0)) == []
