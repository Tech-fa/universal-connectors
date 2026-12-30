from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

import pytest
from key_auth import KeyApi, running_key_api
from openapi_quality import documentation_gaps, missing_error_codes, operations

from google_calendar.helpers import EMAIL, Account, on

PREFIX = "/google-calendar-integration/{integration_id}"
ROUTES = {
    f"GET {PREFIX}/account",
    f"GET {PREFIX}/calendars",
    f"GET {PREFIX}/events",
    f"GET {PREFIX}/calendars/{{calendar_id}}/events/{{event_id}}",
    f"GET {PREFIX}/free-busy",
}


@pytest.fixture
def shipped_api(postgres_database: str) -> Iterator[KeyApi]:
    """The app with every connector it ships."""

    from app.connectors import registry
    from app.connectors.mount import mount_connector_routers
    from app.main import app

    shipped = list(registry.CONNECTORS)
    with running_key_api(postgres_database) as running:
        registry.load_registry(shipped)
        mount_connector_routers(app)
        yield running


def test_every_endpoint_is_documented(shipped_api: KeyApi) -> None:
    from app.main import app
    from app.openapi import documented_routes

    document = shipped_api.anonymous.get("/openapi.json").json()
    ours = {name: operation for name, operation in operations(document) if PREFIX in name}
    assert set(ours) >= ROUTES
    assert {name.split(" ")[0] for name in ours} == {"GET"}, "this connector only reads"
    gaps = [gap for gap in documentation_gaps(document) if PREFIX in gap]
    for route in documented_routes(app):
        path = str(route.path_format)
        if path.startswith(PREFIX):
            gaps += [f"{path}: {code}" for code in missing_error_codes(route, document["paths"][path]["get"])]
    assert gaps == [], "\n".join(gaps)


def test_the_catalogue_lists_every_connector(shipped_api: KeyApi) -> None:
    listed = shipped_api.admin.get("/api/connectors").json()["items"]
    assert [item["name"] for item in listed] == ["Gmail", "Google Calendar", "QuickBooks Online"]


def test_the_workflows_work_as_written(account: Account, google: Any) -> None:
    from app.connectors.google_calendar.workflows import workflows

    google.calendar.busy = {EMAIL: {"busy": []}, "alan@example.com": {"busy": []}}
    google.calendar.put(EMAIL, on("planning", "2026-01-05", attendees=[{"email": "alan@example.com"}]))
    account.connect()
    document = account.api.anonymous.get("/openapi.json").json()
    paths = {
        operation["operationId"]: name.split(" ", 1)[1] for name, operation in operations(document)
    }
    guide = account.api.anonymous.get("/docs/agents.md").text
    params: dict[str, dict[str, Any]] = {
        "/api/integrations": {"connector": "google-calendar", "status": "active"},
        f"{PREFIX}/free-busy": {
            "start": "2026-01-05T09:00:00-05:00",
            "end": "2026-01-05T17:00:00-05:00",
            "calendars": "primary,alan@example.com",
            "min_minutes": 30,
        },
        f"{PREFIX}/calendars/{{calendar_id}}/events/{{event_id}}": {"live": True},
    }
    for workflow in workflows:
        assert f"Google Calendar: {workflow.name}" in guide
        for step in workflow.steps:
            path = paths[step.operation_id]
            sent = dict(params.get(path, {}))
            if path.endswith("/events"):
                sent = {"attendee": "alan@example.com"} if "attendee" in step.instruction else {
                    "after": "2026-01-05",
                    "before": "2026-01-05",
                }
            url = (
                path.replace("{integration_id}", account.id)
                .replace("{calendar_id}", quote(EMAIL, safe=""))
                .replace("{event_id}", "planning")
            )
            response = account.api.anonymous.get(url, params=sent, headers=account.headers)
            assert response.status_code == 200, f"{workflow.name}: {response.text}"
            answer = response.json()
            assert answer.get("items", True) and answer.get("free", True), f"{workflow.name}: nothing found"
