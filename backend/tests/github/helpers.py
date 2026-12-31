"""A connected GitHub integration, with jobs run by hand instead of by the worker thread."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import psycopg
from fakes.github import TOKEN
from key_auth import KeyApi, bearer

FORM = {"token": TOKEN, "repositories": "octo-org/website, octo-org/ops"}
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)


class Account:
    """One integration and the calls a test makes with it."""

    def __init__(self, api: KeyApi) -> None:
        self.api = api
        self.headers = bearer(api.create_key("all", ("read", "manage")))
        self.id = ""

    def submit(self, **settings: Any) -> httpx.Response:
        body = {"connector_slug": "github", "name": "Work", "settings": {**FORM, **settings}}
        response: httpx.Response = self.api.anonymous.post("/api/integrations", json=body, headers=self.headers)
        return response

    def create(self, **settings: Any) -> dict[str, Any]:
        response = self.submit(**settings)
        assert response.status_code == 200, response.text
        created: dict[str, Any] = response.json()
        self.id = created["id"]
        return created

    def connect(self, **settings: Any) -> Account:
        """Create the integration and run the first load."""

        created = self.create(**settings)
        assert created["status"] == "active", created
        self.run_jobs()
        return self

    def problem(self) -> dict[str, Any]:
        """The one problem that the last connection test found."""

        detail = self.detail()
        assert detail["status"] == "error"
        [problem] = detail["last_test"]["problems"]
        found: dict[str, Any] = problem
        return found

    def run_jobs(self) -> None:
        """Do what the worker thread does, until there is nothing left to run."""

        from app.jobs.connector_jobs import enqueue_connect_jobs, enqueue_due_jobs, recover_connector_runs
        from app.jobs.worker import run_once

        for _pass in range(50):
            recover_connector_runs()
            enqueue_due_jobs()
            enqueue_connect_jobs()
            if not run_once():
                return
        raise AssertionError("the jobs do not finish")

    def wait(self, minutes: int) -> None:
        """Let time pass for the core, which plans jobs by the real clock, and run what is due."""

        moved = {
            "jobs": ("run_at",),
            "integrations": ("updated_at", "last_sync_at", "jobs_paused_until"),
            "sync_runs": ("created_at", "ended_at"),
        }
        with psycopg.connect(self.api.database_url) as connection:
            for table, columns in moved.items():
                changes = ", ".join(f"{column} = {column} - interval '{minutes} minutes'" for column in columns)
                connection.execute(f"UPDATE {table} SET {changes}")
        self.run_jobs()

    def sync(self, mode: str = "incremental") -> dict[str, Any]:
        """Start a sync and return its run."""

        started = self.api.anonymous.post(
            f"/api/integrations/{self.id}/sync",
            json={"resource": "github.repository", "mode": mode},
            headers=self.headers,
        )
        assert started.status_code == 202, started.text
        self.run_jobs()
        return self.runs()[0]

    def watch(self) -> None:
        """Add a webhook for issues and comments. Nothing listens at its address."""

        created = self.api.anonymous.post(
            f"/api/integrations/{self.id}/webhooks",
            json={
                "url": "http://127.0.0.1:9/hook",
                "resource_types": ["github.issue", "github.pull_request", "github.comment"],
                "events": ["record.added", "record.updated", "record.deleted"],
            },
            headers=self.headers,
        )
        assert created.status_code == 201, created.text

    def notices(self) -> list[tuple[str, str]]:
        """The webhook events that were queued: type and id of the record."""

        with psycopg.connect(self.api.database_url) as connection:
            rows = connection.execute("SELECT event_type, external_id FROM webhook_deliveries")
            return sorted((str(row[0]), str(row[1])) for row in rows)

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

    def change_settings(self, **settings: Any) -> dict[str, Any]:
        response = self.api.anonymous.patch(
            f"/api/integrations/{self.id}", json={"settings": settings}, headers=self.headers
        )
        assert response.status_code == 200, response.text
        changed: dict[str, Any] = response.json()
        return changed

    def call(self, path: str, **params: Any) -> httpx.Response:
        response: httpx.Response = self.api.anonymous.get(
            f"/github-integration/{self.id}{path}", params=params, headers=self.headers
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

    def ids(self, path: str, **params: Any) -> list[str]:
        """The ids that a list returns, in its order."""

        return [item["id"] for item in self.read(path, **{"limit": 500, **params})["items"]]


def set_now(moment: datetime) -> None:
    """Move the clock of the connector."""

    from app.kit import runtime

    runtime.set_clock(lambda: moment)


def use_the_real_clock() -> None:
    """The core keeps a pause by the real clock, so a test of one needs it."""

    set_now(datetime.now(timezone.utc))


def pass_time(provider: Any, **span: Any) -> None:
    """Let time pass for the connector and for GitHub."""

    provider.now += timedelta(**span)
    set_now(provider.now)


def real_time(provider: Any) -> None:
    """The core keeps a pause by the real clock, so a test of one needs it on both sides."""

    use_the_real_clock()
    provider.now = datetime.now(timezone.utc)
