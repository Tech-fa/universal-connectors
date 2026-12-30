from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from google_calendar.helpers import EMAIL, EVENT, TEAM, Account, all_day, days_later, on, set_now, timed


def test_first_load_stores_calendars_and_events_in_the_range(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("too-old", "2025-12-05"))
    google.calendar.put(EMAIL, on("first", "2025-12-06"))
    google.calendar.put(EMAIL, on("last", "2027-01-05"))
    google.calendar.put(EMAIL, on("too-far", "2027-01-06"))
    google.calendar.put(TEAM, on("shared", "2026-01-07"))
    account.connect()

    assert account.titles() == ["first", "shared", "last"]
    calendars = account.read("/calendars")["items"]
    assert [(item["name"], item["primary"], item["synced"]) for item in calendars] == [
        ("Ada Lovelace", True, True),
        ("Team", False, True),
    ]
    first = google.calendar.event_calls()[0]
    assert first["timeMin"] == "2025-12-06T00:00:00Z"
    assert first["timeMax"] == "2027-01-06T00:00:00Z"
    assert first["singleEvents"] == "true"


def test_the_form_sets_the_range(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("yesterday", "2026-01-04"))
    google.calendar.put(EMAIL, on("today", "2026-01-05"))
    google.calendar.put(EMAIL, on("tomorrow", "2026-01-06"))
    google.calendar.put(EMAIL, on("later", "2026-01-07"))
    account.connect(past_days=0, future_days=1)
    assert account.titles() == ["today", "tomorrow"]


def test_every_page_is_read(account: Account, google: Any) -> None:
    google.calendar.page_size = 2
    for number in range(5):
        google.calendar.add_calendar(f"extra-{number}", summary=f"Extra {number}")
        google.calendar.put(EMAIL, on(f"e{number}", f"2026-01-1{number}"))
    account.connect()
    assert len(account.read("/calendars")["items"]) == 7
    assert account.titles() == [f"e{number}" for number in range(5)]

    for number in range(5):
        google.calendar.put(EMAIL, on(f"e{number}", f"2026-01-1{number}", f"new {number}"))
    assert account.sync()["records_updated"] == 5
    assert account.titles() == [f"new {number}" for number in range(5)]


def test_changes_appear_after_a_sync(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("kept", "2026-01-08"))
    google.calendar.put(EMAIL, on("moved", "2026-01-09"))
    google.calendar.put(EMAIL, on("dropped", "2026-01-10"))
    account.connect()
    before = len(google.calendar.event_calls())

    google.calendar.put(EMAIL, on("moved", "2026-01-07"))
    google.calendar.put(EMAIL, on("added", "2026-01-11"))
    google.calendar.cancel(EMAIL, "dropped")
    run = account.sync()

    assert (run["status"], run["records_added"], run["records_updated"], run["records_deleted"]) == (
        "succeeded",
        1,
        1,
        1,
    )
    assert account.titles() == ["moved", "kept", "added"]
    assert account.deleted() == {f"{EMAIL}/dropped"}
    calls = google.calendar.event_calls()[before:]
    assert len(calls) == 2, "one call for each calendar"
    assert all("syncToken" in call and "timeMin" not in call and "timeMax" not in call for call in calls)


def test_a_sync_without_changes_changes_nothing(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("kept", "2026-01-08"))
    account.connect()
    run = account.sync()
    assert (run["records_added"], run["records_updated"], run["records_deleted"]) == (0, 0, 0)


def test_an_expired_token_reads_everything_again(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("kept", "2026-01-08"))
    google.calendar.put(EMAIL, on("dropped", "2026-01-09"))
    account.connect()
    google.calendar.cancel(EMAIL, "dropped")
    google.calendar.put(EMAIL, on("added", "2026-01-10"))
    google.calendar.expire_tokens()

    assert account.sync()["status"] == "succeeded"
    assert account.titles() == ["kept", "added"]
    assert account.deleted() == {f"{EMAIL}/dropped"}

    google.calendar.put(EMAIL, on("later", "2026-01-11"))
    before = len(google.calendar.event_calls())
    account.sync()
    assert account.titles() == ["kept", "added", "later"]
    assert all("syncToken" in call for call in google.calendar.event_calls()[before:]), "the new token is used"


def test_the_range_moves_forward_and_keeps_the_past(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("oldest", "2025-12-06"))
    google.calendar.put(EMAIL, on("next-year", "2027-01-06"))
    account.connect()
    assert account.titles() == ["oldest"]

    set_now(days_later(1))
    account.sync()
    assert account.titles() == ["oldest", "next-year"], "an event that only became old is not deleted"
    assert account.deleted() == set()


def test_a_full_resync_starts_the_range_again(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("oldest", "2025-12-06"))
    google.calendar.put(EMAIL, on("kept", "2026-01-08"))
    account.connect()
    set_now(days_later(3))
    account.sync("full")
    assert account.titles() == ["kept"]


def test_a_changed_range_is_applied_by_the_next_sync(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("last-month", "2025-12-20"))
    google.calendar.put(EMAIL, on("soon", "2026-01-08"))
    account.connect()
    account.change_settings(past_days=1)
    account.sync()
    assert account.titles() == ["soon"]


def test_only_the_chosen_calendars_are_synced(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("mine", "2026-01-08"))
    google.calendar.put(TEAM, on("shared", "2026-01-09"))
    account.connect(calendars=" Team \n\n")
    assert account.titles() == ["shared"]
    synced = {item["name"]: item["synced"] for item in account.read("/calendars")["items"]}
    assert synced == {"Ada Lovelace": False, "Team": True}

    account.change_settings(calendars="primary")
    account.sync()
    assert account.titles() == ["mine"]
    account.change_settings(calendars="")
    account.sync()
    assert account.titles() == ["mine", "shared"]


def test_a_calendar_that_left_the_account_is_removed(account: Account, google: Any) -> None:
    google.calendar.put(TEAM, on("shared", "2026-01-09"))
    account.connect()
    google.calendar.remove_calendar(TEAM)
    account.sync()
    assert account.titles() == []
    assert [item["name"] for item in account.read("/calendars")["items"]] == ["Ada Lovelace"]


def test_a_list_of_blank_lines_means_every_calendar(account: Account, google: Any) -> None:
    google.calendar.put(TEAM, on("shared", "2026-01-09"))
    account.connect(calendars=" \n\n")
    assert account.titles() == ["shared"]
    assert not account.detail()["last_test"].get("warnings")


def test_a_name_two_calendars_have_means_both(account: Account, google: Any) -> None:
    google.calendar.add_calendar("second-team", summary="Team")
    google.calendar.put(TEAM, on("first", "2026-01-08"))
    google.calendar.put("second-team", on("second", "2026-01-09"))
    account.connect(calendars="Team")
    assert account.titles() == ["first", "second"]
    error = account.refused("/events", 400, calendar="Team")
    assert sorted(error["details"]["calendar_ids"]) == ["second-team", TEAM]
    assert account.titles(calendar="second-team") == ["second"]


def test_the_same_event_in_two_calendars_is_stored_twice(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("both", "2026-01-08", "my copy"))
    google.calendar.put(TEAM, on("both", "2026-01-08", "team copy"))
    account.connect()
    assert account.event("both")["title"] == "my copy"
    assert account.event("both", TEAM)["title"] == "team copy"

    google.calendar.cancel(TEAM, "both")
    account.sync()
    assert account.titles() == ["my copy"]


def _series(series_id: str, *days: str, **fields: Any) -> list[dict[str, Any]]:
    return [
        on(
            f"{series_id}_{day.replace('-', '')}T140000Z",
            day,
            recurringEventId=series_id,
            originalStartTime={"dateTime": f"{day}T09:00:00-05:00"},
            **fields,
        )
        for day in days
    ]


def test_one_event_of_a_series_can_move_or_be_cancelled(account: Account, google: Any) -> None:
    monday, tuesday, wednesday = _series("daily", "2026-01-05", "2026-01-06", "2026-01-07")
    for event in (monday, tuesday, wednesday):
        google.calendar.put(EMAIL, event)
    account.connect()
    assert len(account.events(recurring_event_id="daily")) == 3

    google.calendar.cancel(EMAIL, monday["id"])
    google.calendar.put(
        EMAIL,
        {**tuesday, **timed(tuesday["id"], "2026-01-06T15:00:00-05:00", "2026-01-06T16:00:00-05:00")},
    )
    account.sync()
    left = account.events(recurring_event_id="daily")
    assert [event["id"] for event in left] == [tuesday["id"], wednesday["id"]]
    assert left[0]["start"] == "2026-01-06T15:00:00-05:00"
    assert left[0]["originalStart"] == "2026-01-06T09:00:00-05:00"


def test_an_event_named_in_a_change_wins_over_its_series(account: Account, google: Any) -> None:
    monday, tuesday = _series("daily", "2026-01-05", "2026-01-06")
    google.calendar.put(EMAIL, monday)
    google.calendar.put(EMAIL, tuesday)
    account.connect()
    google.calendar.put(EMAIL, {**monday, "summary": "changed"})
    google.calendar.cancel(EMAIL, "daily")
    account.sync()
    assert account.titles() == ["changed"]


def test_a_cancelled_event_that_still_has_its_details_is_removed(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("dropped", "2026-01-08"))
    account.connect()
    google.calendar.cancel(EMAIL, "dropped", keep_details=True)
    account.sync()
    assert account.titles() == []


def test_a_cancelled_series_removes_its_events(account: Account, google: Any) -> None:
    for event in _series("daily", "2026-01-05", "2026-01-06"):
        google.calendar.put(EMAIL, event)
        google.calendar.put(TEAM, event)
    google.calendar.put(EMAIL, on("other", "2026-01-07"))
    account.connect()
    google.calendar.cancel(EMAIL, "daily")
    account.sync()
    assert [event["calendarId"] for event in account.events(recurring_event_id="daily")] == [TEAM, TEAM]
    assert account.titles(calendar="primary") == ["other"]


def test_a_single_event_that_becomes_a_series_is_replaced(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("daily", "2026-01-05", "single"))
    account.connect()
    google.calendar.forget(EMAIL, "daily")
    for event in _series("daily", "2026-01-05", "2026-01-06"):
        google.calendar.put(EMAIL, event)
    account.sync()
    assert [event["recurringEventId"] for event in account.events()] == ["daily", "daily"]


def test_a_series_that_becomes_a_single_event_is_replaced(account: Account, google: Any) -> None:
    series = _series("daily", "2026-01-05", "2026-01-06")
    for event in series:
        google.calendar.put(EMAIL, event)
    account.connect()
    for event in series:
        google.calendar.forget(EMAIL, event["id"])
    google.calendar.put(EMAIL, on("daily", "2026-01-05", "single"))
    account.sync()
    assert account.titles() == ["single"]


def test_an_event_that_moves_out_of_the_range_is_removed(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("moving", "2026-01-08"))
    account.connect()
    google.calendar.put(EMAIL, on("moving", "2029-01-08"))
    google.calendar.put(EMAIL, on("new-but-far", "2029-01-08"))
    account.sync()
    assert account.titles() == []


def test_all_day_events_follow_the_time_zone_of_the_calendar(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, all_day("trip", "2026-03-07", "2026-03-10"))
    account.connect()
    trip = account.event("trip")
    # The clocks change on 8 March, so the offset differs between the two ends.
    assert (trip["start"], trip["end"]) == ("2026-03-07T00:00:00-05:00", "2026-03-10T00:00:00-04:00")
    assert (trip["allDay"], trip["startDate"], trip["endDate"]) == (True, "2026-03-07", "2026-03-10")

    google.calendar.add_calendar(EMAIL, summary="Ada Lovelace", primary=True, timeZone="Asia/Tokyo")
    account.sync()
    assert account.event("trip")["start"] == "2026-03-07T00:00:00+09:00"


def test_one_refused_calendar_does_not_stop_the_others(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("mine", "2026-01-08"))
    google.calendar.put(TEAM, on("shared", "2026-01-09"))
    account.connect()
    google.calendar.refused.add(TEAM)
    google.calendar.put(EMAIL, on("new", "2026-01-10"))

    assert account.sync()["status"] == "succeeded"
    assert account.titles() == ["mine", "shared", "new"], "a refusal is not a deletion"
    [warning] = account.detail()["last_test"]["warnings"]
    assert warning["field"] == "calendar_access"
    assert warning["hint"].endswith(": Team")

    google.calendar.refused.clear()
    google.calendar.put(TEAM, on("shared", "2026-01-09", "shared again"))
    account.sync()
    assert account.titles() == ["mine", "shared again", "new"]
    assert not account.detail()["last_test"].get("warnings")


def test_a_full_resync_keeps_the_events_of_a_refused_calendar(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("mine", "2026-01-08"))
    google.calendar.put(TEAM, on("shared", "2026-01-09"))
    account.connect()
    google.calendar.refused.add(TEAM)
    google.calendar.cancel(EMAIL, "mine")
    assert account.sync("full")["status"] == "succeeded"
    assert account.titles() == ["shared"], "a refusal is not a deletion"
    assert account.detail()["last_test"]["warnings"][0]["hint"].endswith(": Team")

    google.calendar.refused.clear()
    google.calendar.cancel(TEAM, "shared")
    account.sync()
    assert account.titles() == []


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_a_calendar_that_fails_does_not_hold_up_the_others(account: Account, google: Any, mode: str) -> None:
    google.calendar.put(EMAIL, on("mine", "2026-01-08"))
    account.connect()
    google.calendar.put(TEAM, on("shared", "2026-01-09"))
    google.calendar.fail(f"/calendars/{EMAIL}/events", 500, "backendError", times=4)
    account.sync(mode)
    assert account.runs()[1]["error"] == "Google Calendar did not answer."
    assert account.titles() == ["mine", "shared"]


def test_a_lost_scope_stops_the_sync_at_once(account: Account, google: Any) -> None:
    account.connect()
    before = len(google.calendar.event_calls())
    google.calendar.fail("/events", 403, "insufficientPermissions")
    account.sync()
    assert len(google.calendar.event_calls()) == before + 1
    assert "calendar.readonly" in account.runs()[1]["error"]


def test_a_token_google_calls_invalid_is_replaced(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("kept", "2026-01-08"))
    account.connect()
    google.calendar.put(EMAIL, on("added", "2026-01-09"))
    google.calendar.fail(f"/calendars/{EMAIL}/events", 400, "invalid")
    assert account.sync()["status"] == "succeeded"
    assert account.titles() == ["kept", "added"]


def test_a_wider_range_that_was_taken_back_leaves_nothing(account: Account, google: Any) -> None:
    google.calendar.page_size = 1
    google.calendar.put(EMAIL, on("old", "2025-11-20"))
    google.calendar.put(EMAIL, on("kept", "2026-01-08"))
    account.connect()
    account.change_settings(past_days=60)
    original = google.calendar.answer

    def fail_on_second_page(method: str, path: str, query: dict[str, str], *args: Any, **kwargs: Any) -> Any:
        if query.get("pageToken") and path.endswith("/events"):
            return 500, {"error": {"code": 500, "message": "Broken"}}, {}
        return original(method, path, query, *args, **kwargs)

    google.calendar.answer = fail_on_second_page
    account.sync()
    assert account.titles() == ["old", "kept"]
    google.calendar.answer = original
    account.change_settings(past_days=30)
    _release_retries(account)
    account.run_jobs()
    assert account.titles() == ["kept"]


def test_calendars_with_more_events_than_one_page_of_the_store(account: Account, google: Any) -> None:
    for number in range(1100):
        google.calendar.put(TEAM, on(f"e{number}", "2026-01-08"))
    google.calendar.put(EMAIL, on("mine", "2026-01-09"))
    account.connect()
    assert account.runs()[0]["records_added"] == 1103  # with the two calendars

    google.calendar.cancel(TEAM, "e7")
    set_now(days_later(1))
    assert account.sync()["records_deleted"] == 1, "the daily full read finds what is gone"
    google.calendar.remove_calendar(TEAM)
    assert account.sync()["status"] == "succeeded"
    assert account.titles(limit=500) == ["mine"]


def test_deletes_are_split_into_batches(
    account: Account, google: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.google_calendar import sync

    monkeypatch.setattr(sync, "DELETE_BATCH", 2)
    for number in range(5):
        google.calendar.put(TEAM, on(f"e{number}", "2026-01-08"))
    account.connect()
    google.calendar.remove_calendar(TEAM)
    assert account.sync()["records_deleted"] == 6  # with the calendar
    assert account.titles() == []


def test_sync_now_in_the_web_app_syncs_events(account: Account) -> None:
    """The page sends the first resource of the catalogue."""

    account.connect()
    connector = account.api.admin.get("/api/connectors/google-calendar").json()
    assert connector["resources"][0] == EVENT


def test_a_missing_calendar_is_shown_until_it_is_found(account: Account, google: Any) -> None:
    account.connect(calendars="primary\nPlans")
    account.sync()
    [warning] = account.detail()["last_test"]["warnings"]
    assert warning["hint"].endswith("Not found: Plans")
    google.calendar.add_calendar("plans-id", summary="Plans")
    account.sync()
    detail = account.detail()
    assert not detail["last_test"].get("warnings")
    assert detail["last_error"] is None


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_a_run_that_stops_half_way_loses_nothing(account: Account, google: Any, mode: str) -> None:
    google.calendar.page_size = 1
    google.calendar.put(EMAIL, on("a", "2026-01-08"))
    google.calendar.put(EMAIL, on("b", "2026-01-09"))
    account.connect()
    google.calendar.put(EMAIL, on("a", "2026-01-08", "a2"))
    google.calendar.put(EMAIL, on("b", "2026-01-09", "b2"))

    original = google.calendar.answer

    def fail_on_second_page(method: str, path: str, query: dict[str, str], *args: Any, **kwargs: Any) -> Any:
        if path.endswith("/events") and query.get("pageToken"):
            return 500, {"error": {"code": 500, "message": "Broken"}}, {}
        return original(method, path, query, *args, **kwargs)

    google.calendar.answer = fail_on_second_page
    run = account.sync(mode)
    assert run["status"] == "queued", "the failed run is tried again"
    assert account.runs()[1]["error"] == "Google Calendar did not answer."
    assert account.titles() == ["a2", "b"]

    google.calendar.answer = original
    set_now(days_later(0) + timedelta(minutes=1))
    _release_retries(account)
    account.run_jobs()
    assert account.titles() == ["a2", "b2"]


def _release_retries(account: Account) -> None:
    with psycopg.connect(account.api.database_url) as connection:
        connection.execute("UPDATE jobs SET run_at = now() WHERE status = 'queued' AND type LIKE 'google-calendar.%'")
        connection.execute("UPDATE integrations SET jobs_paused_until = NULL")


def test_a_rate_limit_pauses_the_sync(account: Account, google: Any, waits: list[float]) -> None:
    account.connect()
    google.calendar.put(EMAIL, on("new", "2026-01-08"))
    google.calendar.fail("/events", 403, "rateLimitExceeded", times=4)
    set_now(_real_now())
    account.sync()
    runs = account.runs()
    assert "rate-limited" in str([run["error"] for run in runs])
    assert waits == [1.0, 2.0, 4.0]
    with psycopg.connect(account.api.database_url) as connection:
        row = connection.execute("SELECT jobs_paused_until - now() FROM integrations").fetchone()
    assert row is not None and timedelta(seconds=30) < row[0] <= timedelta(seconds=60)
    assert account.detail()["status"] == "active"

    _release_retries(account)
    account.run_jobs()
    assert "new" in account.titles()


def _real_now() -> Any:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


def test_the_sync_is_scheduled(account: Account, google: Any) -> None:
    account.connect()
    google.calendar.put(EMAIL, on("new", "2026-01-08"))
    account.run_jobs()
    assert account.titles() == [], "five minutes have not passed"
    with psycopg.connect(account.api.database_url) as connection:
        connection.execute("UPDATE integrations SET updated_at = updated_at - interval '5 minutes'")
        connection.execute("UPDATE sync_runs SET ended_at = ended_at - interval '5 minutes'")
    account.run_jobs()
    assert account.titles() == ["new"]


def test_a_character_the_database_refuses_does_not_stop_the_sync(account: Account, google: Any) -> None:
    google.calendar.put(EMAIL, on("odd", "2026-01-08", "Plan\x00ning"))
    account.connect()
    assert account.titles() == ["Planning"]


def test_a_very_long_event_id_is_stored(account: Account, google: Any) -> None:
    long_id = "x" * 1024
    google.calendar.put(EMAIL, on(long_id, "2026-01-08", "imported"))
    account.connect()
    assert account.event(long_id)["id"] == long_id
    google.calendar.cancel(EMAIL, long_id)
    account.sync()
    assert account.titles() == []


def test_records_api_filters_events(account: Account, google: Any) -> None:
    guests = [{"email": "Alan@Example.com", "responseStatus": "accepted"}]
    google.calendar.put(EMAIL, on("with-alan", "2026-01-08", attendees=guests))
    google.calendar.put(EMAIL, on("alone", "2026-01-09", status="tentative"))
    account.connect()

    def found(**params: str) -> list[str]:
        return [item["data"]["id"] for item in account.read(f"/records/{EVENT}", **params)["items"]]

    assert found(**{"start[gte]": "2026-01-09T00:00:00Z"}) == ["alone"]
    assert found(**{"end[lte]": "2026-01-09T00:00:00Z"}) == ["with-alan"]
    assert found(**{"attendeeEmails[contains]": "alan@example.com"}) == ["with-alan"]
    assert found(status="tentative") == ["alone"]
    assert sorted(found(calendarId=EMAIL)) == ["alone", "with-alan"]
