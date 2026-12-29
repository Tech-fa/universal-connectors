"""A connected Google Calendar integration, with jobs run by hand instead of by the worker thread."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlparse

import httpx
import psycopg
from key_auth import KeyApi, bearer

EMAIL = "ada@example.com"
TEAM = "team#shared@group.calendar.example.com"
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
SETTINGS = {"client_id": "calendar-client-uc128", "client_secret": "calendar-client-secret-uc128"}
EVENT = "google-calendar.event"
CALENDAR = "google-calendar.calendar"


def timed(event_id: str, start: str, end: str, title: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "id": event_id,
        "summary": title or event_id,
        "start": {"dateTime": start, "timeZone": "America/Toronto"},
        "end": {"dateTime": end, "timeZone": "America/Toronto"},
        **fields,
    }


def on(event_id: str, day: str, title: str = "", **fields: Any) -> dict[str, Any]:
    """An event from 9 to 10 in the morning in Toronto."""

    return timed(event_id, f"{day}T09:00:00-05:00", f"{day}T10:00:00-05:00", title, **fields)


def all_day(event_id: str, first: str, after_last: str, **fields: Any) -> dict[str, Any]:
    return {"id": event_id, "summary": event_id, "start": {"date": first}, "end": {"date": after_last}, **fields}


class Account:
    """One integration and the calls a test makes with it."""

    def __init__(self, api: KeyApi, google: Any) -> None:
        self.api = api
        self.google = google
        self.calendar = google.calendar
        self.headers = bearer(api.create_key("all", ("read", "manage", "write")))
        self.id = ""

    def create(self, **settings: Any) -> dict[str, Any]:
        response = self.api.anonymous.post(
            "/api/integrations",
            json={
                "connector_slug": "google-calendar",
                "name": "Calendar",
                "settings": {**SETTINGS, **settings},
            },
            headers=self.headers,
        )
        assert response.status_code == 200, response.text
        created: dict[str, Any] = response.json()
        self.id = created["id"]
        return created

    def authorization_url(self) -> str:
        started = self.api.anonymous.post(f"/api/integrations/{self.id}/connect", headers=self.headers)
        assert started.status_code == 200, started.text
        url: str = started.json()["authorization_url"]
        return url

    def sign_in(self) -> str:
        jumped = httpx.get(self.authorization_url(), follow_redirects=False, timeout=5.0)
        parsed = urlparse(jumped.headers["location"])
        page = self.api.anonymous.get(f"{parsed.path}?{parsed.query}", headers=self.headers)
        assert page.status_code == 200, page.text
        return str(page.text)

    def connect(self, **settings: Any) -> Account:
        """Create the integration, sign in, and run the first load."""

        self.create(**settings)
        assert "Connected" in self.sign_in(), self.detail()
        self.run_jobs()
        return self

    def run_jobs(self) -> None:
        """Queue what is due now and run it, like the worker thread does."""

        from app.jobs.connector_jobs import enqueue_connect_jobs, enqueue_due_jobs
        from app.jobs.worker import run_once

        enqueue_connect_jobs()
        enqueue_due_jobs()
        for _step in range(50):
            if not run_once():
                return
        raise AssertionError("the jobs do not finish")

    def sync(self, mode: str = "incremental") -> dict[str, Any]:
        """Start a sync and return its run."""

        started = self.api.anonymous.post(
            f"/api/integrations/{self.id}/sync", json={"resource": EVENT, "mode": mode}, headers=self.headers
        )
        assert started.status_code == 202, started.text
        self.run_jobs()
        return self.runs()[0]

    def runs(self) -> list[dict[str, Any]]:
        listed = self.api.anonymous.get(f"/api/integrations/{self.id}/sync-runs", headers=self.headers)
        assert listed.status_code == 200, listed.text
        items: list[dict[str, Any]] = listed.json()["items"]
        return items

    def detail(self) -> dict[str, Any]:
        response = self.api.anonymous.get(f"/api/integrations/{self.id}", headers=self.headers)
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()
        return found

    def change_settings(self, **settings: Any) -> None:
        response = self.api.anonymous.patch(
            f"/api/integrations/{self.id}", json={"settings": settings}, headers=self.headers
        )
        assert response.status_code == 200, response.text

    def call(self, path: str, **params: Any) -> httpx.Response:
        response: httpx.Response = self.api.anonymous.get(
            f"/google-calendar-integration/{self.id}{path}", params=params, headers=self.headers
        )
        return response

    def read(self, path: str, **params: Any) -> Any:
        response = self.call(path, **params)
        assert response.status_code == 200, response.text
        return response.json()

    def refused(self, path: str, answered: int, **params: Any) -> dict[str, Any]:
        response = self.call(path, **params)
        assert response.status_code == answered, response.text
        error: dict[str, Any] = response.json()["error"]
        return error

    def events(self, **params: Any) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = self.read("/events", **params)["items"]
        return items

    def titles(self, **params: Any) -> list[str]:
        return [event["title"] for event in self.events(**params)]

    def event(self, event_id: str, calendar: str = EMAIL, **params: Any) -> Any:
        return self.read(f"/calendars/{quote(calendar, safe='')}/events/{event_id}", **params)

    def deleted(self) -> set[str]:
        """Stored ids that were marked as deleted."""

        with psycopg.connect(self.api.database_url) as connection:
            rows = connection.execute(
                "SELECT external_id FROM records WHERE deleted_at IS NOT NULL AND integration_id = %s", (self.id,)
            )
            return {str(row[0]) for row in rows}


def set_now(moment: datetime) -> None:
    from app.kit import runtime

    runtime.set_clock(lambda: moment)


def days_later(days: int) -> datetime:
    return NOW + timedelta(days=days)
