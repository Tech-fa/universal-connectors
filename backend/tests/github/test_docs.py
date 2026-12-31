from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from key_auth import KeyApi, running_key_api
from openapi_quality import documentation_gaps, missing_error_codes, operations

from github.helpers import Account

PREFIX = "/github-integration/{integration_id}"
LISTS = ("repositories", "issues", "pull-requests", "comments", "releases")
ROUTES = {
    *(f"GET {PREFIX}/{name}" for name in LISTS),
    *(f"GET {PREFIX}/{name}/{{record_id}}" for name in LISTS),
    f"GET {PREFIX}/threads/{{owner}}/{{name}}/{{number}}",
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

    from app.connectors.github import routes

    empty = {"user": None, "labels": None, "assignees": None}
    provider.add_issue(8, "Bare", **empty)
    provider.add_pull_request(9, "Bare", requested_reviewers=None, head=None, **empty)
    comment = provider.comment(8, "", user=None)
    release = provider.add_release("v1", author=None, published_at=None)
    account.connect()
    models = {
        "repositories/100": routes.GitHubRepositoryOut,
        "issues/10008": routes.GitHubIssueOut,
        "pull-requests/100009": routes.GitHubPullRequestOut,
        f"comments/comment-{comment['id']}": routes.GitHubCommentOut,
        f"releases/{release['id']}": routes.GitHubReleaseOut,
    }
    for path, model in models.items():
        record = account.read(f"/{path}")
        assert set(record) == set(model.model_fields), path
        model.model_validate(record, strict=True)


def test_the_workflows_work_as_written(account: Account, provider: Any) -> None:
    from app.connectors.github.workflows import workflows

    provider.items[100, "pulls"][100002].update(state="closed", merged_at=provider.time())
    provider.add_release("v1")
    account.connect()
    document = account.api.anonymous.get("/openapi.json").json()
    paths = {operation["operationId"]: name.split(" ", 1)[1] for name, operation in operations(document)}
    guide = account.api.anonymous.get("/docs/agents.md").text
    find = {"connector": "github", "status": "active"}
    since = {"repository": "octo-org/website", "updated_after": "2026-01-05T00:00:00Z"}
    sent: dict[str, list[dict[str, str]]] = {
        "Find the issue that a customer writes about": [find, {"q": "checkout"}, {}],
        "See whether a fix is released": [
            find,
            {"q": "checkout", "state": "merged"},
            {"repository": "octo-org/website"},
        ],
        "Catch up on a repository": [find, since, since],
    }
    assert {workflow.name for workflow in workflows} == set(sent)
    for workflow in workflows:
        assert f"GitHub: {workflow.name}" in guide
        for step, params in zip(workflow.steps, sent[workflow.name], strict=True):
            for name in params:
                assert name in step.instruction, f"{workflow.name}: {name}"
            url = paths[step.operation_id].replace("{integration_id}", account.id).replace("{owner}/{name}/{number}", "octo-org/website/1")
            response = account.api.anonymous.get(url, params=params, headers=account.headers)
            assert response.status_code == 200, f"{workflow.name}: {response.text}"
            assert response.json().get("items", True), f"{workflow.name}: nothing found with {params}"
