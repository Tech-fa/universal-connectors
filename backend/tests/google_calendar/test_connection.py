from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from google_calendar.helpers import EMAIL, Account

READ = "https://www.googleapis.com/auth/calendar.readonly"
WRITE = "https://www.googleapis.com/auth/calendar.events"


@pytest.mark.parametrize(("access", "scopes"), [("read_only", {READ}), ("read_write", {READ, WRITE})])
def test_sign_in_asks_for_the_chosen_access(account: Account, access: str, scopes: set[str]) -> None:
    created = account.create(access=access)
    assert created["status"] == "connecting"
    query = parse_qs(urlparse(account.authorization_url()).query)
    assert set(query["scope"][0].split()) == scopes
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]


def test_connect_stores_the_address(account: Account) -> None:
    account.connect()
    detail = account.detail()
    assert detail["status"] == "active"
    assert detail["last_test"] == {"ok": True, "email": EMAIL}
    assert account.read("/account") == {"email": EMAIL, "timeZone": "America/Toronto"}


def test_the_time_zone_is_known_before_the_first_sync(account: Account, google: Any) -> None:
    google.calendar.busy = {"primary": {"busy": []}}
    account.create()
    account.sign_in()
    assert account.read("/account")["timeZone"] == "America/Toronto"
    answer = account.read("/free-busy", start="2026-01-05", end="2026-01-05")
    assert (answer["start"], answer["end"]) == ("2026-01-05T05:00:00Z", "2026-01-06T05:00:00Z")


def test_a_scope_left_out_fails_and_is_named(account: Account, google: Any) -> None:
    account.create(access="read_write")
    google.granted_scopes = READ
    assert "Could not connect" in account.sign_in()
    detail = account.detail()
    assert detail["status"] == "error"
    assert WRITE in detail["last_error"]
    assert READ not in detail["last_error"]


def test_another_account_is_refused(account: Account, google: Any) -> None:
    account.connect()
    google.calendar.add_calendar(EMAIL, primary=False)
    google.calendar.add_calendar("eve@example.com", primary=True)
    assert "Could not connect" in account.sign_in()
    assert "already connected to ada@example.com, not eve@example.com" in account.detail()["last_error"]


def test_the_api_that_is_not_enabled_is_explained(account: Account, google: Any) -> None:
    account.create()
    google.calendar.fail("/calendarList", 403, "accessNotConfigured")
    assert "Could not connect" in account.sign_in()
    problem = account.detail()["last_test"]["problems"][0]
    assert problem["message"] == "The Google Calendar API is not enabled in the Google Cloud project."
    assert "enable the Google Calendar API" in problem["hint"]


def test_a_calendar_that_does_not_exist_is_a_warning(account: Account) -> None:
    account.create(calendars="primary\nTeem\n")
    assert "Connected" in account.sign_in()
    detail = account.detail()
    assert detail["status"] == "active"
    [warning] = detail["last_test"]["warnings"]
    assert warning["field"] == "calendars"
    assert warning["hint"].endswith("Not found: Teem")


@pytest.mark.parametrize(
    "bad", [{"past_days": -1}, {"future_days": 0}, {"future_days": 1826}, {"access": "everything"}]
)
def test_the_form_refuses_values_out_of_range(account: Account, bad: dict[str, Any]) -> None:
    response = account.api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "google-calendar", "name": "x", "settings": {"client_id": "a", "client_secret": "b", **bad}},
        headers=account.headers,
    )
    assert response.status_code == 422, response.text
