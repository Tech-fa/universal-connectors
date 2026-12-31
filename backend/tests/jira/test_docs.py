from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from key_auth import KeyApi, running_key_api
from openapi_quality import documentation_gaps, missing_error_codes, operations

from jira.helpers import Account

PREFIX = "/jira-integration/{integration_id}"
ROUTES = {f"GET {PREFIX}/{name}" for name in ("projects", "issues", "comments", "sprints")} | {
    f"GET {PREFIX}/projects/{{record_id}}",
    f"GET {PREFIX}/issues/{{issue}}",
    f"GET {PREFIX}/comments/{{record_id}}",
    f"GET {PREFIX}/sprints/{{record_id}}",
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
    ours = {name for name, _operation in operations(document) if PREFIX in name}
    assert ours >= ROUTES
    assert {name.split(" ")[0] for name in ours} == {"GET"}, "this connector only reads"
    gaps = [gap for gap in documentation_gaps(document) if PREFIX in gap]
    for route in documented_routes(app):
        path = str(route.path_format)
        if path.startswith(PREFIX):
            gaps += [f"{path}: {code}" for code in missing_error_codes(route, document["paths"][path]["get"])]
    assert gaps == [], "\n".join(gaps)


def test_the_stored_records_match_the_documented_answers(account: Account, provider: Any) -> None:
    """A record with nothing filled in still has every documented field, with the documented type."""

    from app.connectors.jira import routes

    provider.add_issue("8", "WEB-8", priority=None, reporter=None, labels=None, components=None, issuelinks=None)
    provider.comment("8", "91", "", author=None, body=None)
    provider.sprints["41"] = {"id": 41, "name": "Bare", "state": "future"}
    provider.projects["100"] = ("WEB", "")
    account.connect()
    models = {
        "projects/100": routes.JiraProjectOut,
        "issues/8": routes.JiraIssueOut,
        "comments/91": routes.JiraCommentOut,
        "sprints/41": routes.JiraSprintOut,
    }
    for path, model in models.items():
        record = account.read(f"/{path}")
        assert set(record) == set(model.model_fields), path
        model.model_validate(record, strict=True)


def test_the_workflows_work_as_written(account: Account, provider: Any) -> None:
    from app.connectors.jira.workflows import workflows

    provider.comment("1", "91", "Waiting")
    account.connect()
    document = account.api.anonymous.get("/openapi.json").json()
    paths = {operation["operationId"]: name.split(" ", 1)[1] for name, operation in operations(document)}
    guide = account.api.anonymous.get("/docs/agents.md").text
    find = {"connector": "jira", "status": "active"}
    sent: dict[str, list[dict[str, str]]] = {
        "Report on the current sprint": [find, {"state": "active"}, {"sprint": "37"}],
        "Find out why an issue is blocked": [find, {}, {"issue": "WEB-1", "sort": "-created"}],
        "Catch up on a project": [find, {"project": "WEB", "updated_after": "2026-01-05T00:00:00Z"}],
    }
    assert {workflow.name for workflow in workflows} == set(sent)
    for workflow in workflows:
        assert f"Jira: {workflow.name}" in guide
        for step, params in zip(workflow.steps, sent[workflow.name], strict=True):
            for name in params:
                assert name in step.instruction, f"{workflow.name}: {name}"
            url = paths[step.operation_id].replace("{integration_id}", account.id).replace("{issue}", "WEB-1")
            response = account.api.anonymous.get(url, params=params, headers=account.headers)
            assert response.status_code == 200, f"{workflow.name}: {response.text}"
            assert response.json().get("items", True), f"{workflow.name}: nothing found with {params}"
