"""A connected QuickBooks integration, with jobs run by hand instead of by the worker thread."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
import psycopg
from key_auth import KeyApi, bearer

COMPANY = "4620816365012345678"
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
SETTINGS = {
    "client_id": "quickbooks-client-uc155",
    "client_secret": "quickbooks-client-secret-uc155",
    "company_id": COMPANY,
}


def ref(record_id: str, name: str = "") -> dict[str, str]:
    return {"value": record_id, "name": name} if name else {"value": record_id}


def invoice(number: str, *, customer: tuple[str, str] = ("1", "Red Rock Diner"), **fields: Any) -> dict[str, Any]:
    return {
        "DocNumber": number,
        "CustomerRef": ref(*customer),
        "TxnDate": "2026-01-02",
        "DueDate": "2026-02-01",
        "TotalAmt": 100.0,
        "Balance": 100.0,
        "CurrencyRef": ref("USD", "United States Dollar"),
        **fields,
    }


class Account:
    """One integration and the calls a test makes with it."""

    def __init__(self, api: KeyApi, intuit: Any) -> None:
        self.api = api
        self.intuit = intuit
        self.headers = bearer(api.create_key("all", ("read", "manage")))
        self.id = ""

    def submit(self, **settings: Any) -> httpx.Response:
        body = {"connector_slug": "quickbooks", "name": "Books", "settings": {**SETTINGS, **settings}}
        response: httpx.Response = self.api.anonymous.post("/api/integrations", json=body, headers=self.headers)
        return response

    def create(self, **settings: Any) -> dict[str, Any]:
        response = self.submit(**settings)
        assert response.status_code == 200, response.text
        created: dict[str, Any] = response.json()
        self.id = created["id"]
        return created

    def sign_in(self) -> str:
        started = self.api.anonymous.post(f"/api/integrations/{self.id}/connect", headers=self.headers)
        assert started.status_code == 200, started.text
        jumped = httpx.get(started.json()["authorization_url"], follow_redirects=False, timeout=5.0)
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
            json={"resource": "quickbooks.invoice", "mode": mode},
            headers=self.headers,
        )
        assert started.status_code == 202, started.text
        self.run_jobs()
        return self.runs()[0]

    def watch(self, *resources: str) -> None:
        """Add a webhook for these resources. Nothing listens at its address."""

        created = self.api.anonymous.post(
            f"/api/integrations/{self.id}/webhooks",
            json={
                "url": "http://127.0.0.1:9/hook",
                "resource_types": list(resources),
                "events": ["record.added", "record.updated", "record.deleted"],
            },
            headers=self.headers,
        )
        assert created.status_code == 201, created.text

    def events(self) -> list[tuple[str, str]]:
        """The webhook events that were queued: type and id of the record."""

        with psycopg.connect(self.api.database_url) as connection:
            rows = connection.execute("SELECT event_type, external_id FROM webhook_deliveries ORDER BY seq")
            return [(str(row[0]), str(row[1])) for row in rows]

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
            f"/quickbooks-integration/{self.id}{path}", params=params, headers=self.headers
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

    def items(self, path: str, **params: Any) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.read(path, **params)["items"]
        return found

    def numbers(self, **params: Any) -> list[str]:
        """The numbers of the invoices that a list returns."""

        return [item["number"] for item in self.items("/invoices", **params)]

    def ids(self, path: str, **params: Any) -> set[str]:
        return {item["id"] for item in self.items(path, limit=500, **params)}



def set_now(intuit: Any, moment: datetime) -> None:
    """Move the clock here and at Intuit."""

    from app.kit import runtime

    intuit.now = moment
    runtime.set_clock(lambda: moment)


def use_the_real_clock(intuit: Any) -> None:
    """The core keeps a pause by the real clock, so a test of one needs it."""

    set_now(intuit, datetime.now(timezone.utc))


def later(**span: Any) -> datetime:
    return NOW + timedelta(**span)
