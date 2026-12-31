from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from jira.helpers import Account, pass_time

ANA = {"accountId": "5b10ac8d82e05b22cc7d4ef5", "displayName": "Ana Ruiz", "emailAddress": "Ana@example.com"}
HIDDEN = {"accountId": "712020:0a1b2c3d-aaaa-bbbb-cccc-000000000000", "displayName": "Kim Li"}


@pytest.fixture
def busy(account: Account, provider: Any) -> Account:
    """Six issues, each changed an hour after the one before it."""

    provider.add_sprint(38, "Sprint 13", "future")
    was = [{"id": 37}, {"id": 38}]
    first = provider.now
    rows: list[tuple[str, dict[str, Any]]] = [
        ("1", {"assignee": ANA, "labels": ["security"], "parent": {"id": "3", "key": "WEB-3"}}),
        ("2", {"assignee": HIDDEN}),
        ("3", {"issuetype": {"name": "Epic"}, "customfield_9": was}),
        ("4", {"issuetype": {"name": "Bug"}, "customfield_9": [{"id": 38}], "labels": ["security", "web"]}),
    ]
    provider.add_issue("3", "WEB-3", "Launch the shop")
    provider.add_issue("4", "WEB-4", "Login fails")
    for hours, (issue_id, fields) in enumerate(rows):
        provider.now = first + timedelta(hours=hours)
        provider.change(issue_id, **fields)
    provider.set_status("4", "In Progress")
    provider.set_status("3", "Done")
    provider.now = first
    return account.connect()


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"sort": "updated"}, ["1", "2", "3", "4"]),
        ({}, ["4", "3", "2", "1"]),
        ({"project": "WEB"}, ["4", "3", "1"]),
        ({"project": "web"}, ["4", "3", "1"]),
        ({"project": "200"}, ["2"]),
        ({"status": "In Progress"}, ["4"]),
        ({"status_category": "todo"}, ["2", "1"]),
        ({"status_category": "done"}, ["3"]),
        ({"type": "Bug"}, ["4"]),
        ({"assignee": "ana@example.com"}, ["1"]),
        ({"assignee": "Ana Ruiz"}, ["1"]),
        ({"assignee": "5b10ac8d82e05b22cc7d4ef5"}, ["1"]),
        ({"assignee": "712020:0a1b2c3d-aaaa-bbbb-cccc-000000000000"}, ["2"]),
        ({"assignee": "Kim Li"}, ["2"]),
        ({"assignee": "unassigned"}, ["4", "3"]),
        ({"assignee": "Nobody"}, []),
        ({"sprint": "Sprint 13"}, ["4", "3"]),
        ({"sprint": "37"}, ["3", "1"]),
        ({"sprint": "38", "status": "Done"}, ["3"]),
        ({"label": "security"}, ["4", "1"]),
        ({"parent": "web-3"}, ["1"]),
        ({"updated_after": "2026-01-05T14:00:00Z"}, ["4", "3"]),
        ({"updated_after": "2026-01-05T15:00:00+02:00", "updated_before": "2026-01-05T14:00:00Z"}, ["2"]),
        ({"q": "login"}, ["4"]),
        ({"q": "certificate", "status": "To Do"}, ["1"]),
    ],
)
def test_issue_filters(busy: Account, filters: dict[str, str], expected: list[str]) -> None:
    found = busy.ids("/issues", **filters)
    # The last two changes were made at the same moment.
    assert sorted(found) == sorted(expected)
    assert [item for item in found if item in "12"] == [item for item in expected if item in "12"]


def test_a_blank_filter_is_not_ignored(busy: Account) -> None:
    assert busy.ids("/issues", assignee="unassigned", status="Nothing") == []
    assert busy.ids("/issues", status=" ") == []


def test_lists_have_pages(busy: Account) -> None:
    first = busy.read("/issues", limit=3)
    second = busy.read("/issues", limit=3, cursor=first["next_cursor"])
    assert sorted(item["id"] for page in (first, second) for item in page["items"]) == ["1", "2", "3", "4"]
    assert second["next_cursor"] is None


def test_two_sprints_with_one_name_are_not_mixed_up(account: Account, provider: Any) -> None:
    provider.add_sprint(40, "Sprint 12", "closed")
    account.connect()
    error = account.refused("/issues", 400, sprint="Sprint 12")
    assert error["details"] == {"ids": ["37", "40"]}


@pytest.mark.parametrize(
    ("path", "filters"),
    [
        ("/issues", {"project": "NOPE"}),
        ("/issues", {"sprint": "Sprint 99"}),
        ("/comments", {"issue": "WEB-99"}),
        ("/comments", {"project": "NOPE"}),
    ],
)
def test_an_unknown_name_does_not_look_like_an_empty_one(busy: Account, path: str, filters: dict[str, str]) -> None:
    error = busy.refused(path, 404, **filters)
    assert error["message"].endswith("is stored.")


@pytest.mark.parametrize(
    ("path", "filters"),
    [
        ("/issues", {"statuss": "Done"}),
        ("/issues", {"updated_after": "2026-01-05"}),
        ("/issues", {"updated_before": "yesterday"}),
        ("/issues", {"updated_after": "0001-01-01T00:00:00+14:00"}),
        ("/issues", {"q": " "}),
        ("/issues", {"project": "a\x00b"}),
        ("/issues", {"sprint": "a\x00b"}),
        ("/comments", {"issue": "a\x00b"}),
        ("/comments", {"since": "2026"}),
        ("/projects", {"key": "WEB"}),
        ("/sprints", {"q": "a\x00b"}),
    ],
)
def test_a_wrong_parameter_is_refused(account: Account, path: str, filters: dict[str, str]) -> None:
    account.connect()
    assert account.refused(path, 400, **filters)["code"] == "invalid_request"


@pytest.mark.parametrize(
    ("path", "filters"),
    [("/issues", {"status_category": "blocked"}), ("/issues", {"sort": "priority"}), ("/sprints", {"state": "open"})],
)
def test_a_value_that_is_not_a_choice_is_refused(account: Account, path: str, filters: dict[str, str]) -> None:
    account.connect()
    assert account.refused(path, 422, **filters)["code"] == "validation_failed"


def test_what_was_removed_is_not_known_any_more(account: Account, provider: Any) -> None:
    account.connect()
    account.change_settings(projects="WEB")
    del provider.sprints["37"]
    account.sync()
    assert account.refused("/issues", 404, project="200")["code"] == "not_found"
    assert account.refused("/issues", 404, sprint="37")["code"] == "not_found"
    provider.move("1", "OPS-7")
    assert "not synced" in account.refused("/issues/1", 404, live=True)["message"]


@pytest.mark.parametrize("live", [False, True])
def test_a_link_and_a_parent_show_the_other_issue_as_it_is_now(account: Account, provider: Any, live: bool) -> None:
    other = {"id": "2", "key": "OPS-1", "fields": {"summary": "Old title", "status": {"name": "To Do"}}}
    links = [{"type": {"inward": "is blocked by"}, "inwardIssue": other}]
    provider.change("1", issuelinks=links, parent={"id": "2", "key": "OPS-1"})
    account.connect()
    pass_time(provider, hours=3)
    provider.set_status("2", "Done")
    provider.move("2", "WEB-2")
    account.sync()
    issue = account.read("/issues/1", live=live)
    link = {"relation": "is blocked by", "id": "2", "key": "WEB-2", "summary": "Replace the server", "status": "Done"}
    assert (issue["links"], issue["parentKey"]) == ([link], "WEB-2")
    assert account.read("/issues", project="WEB", status="To Do")["items"][0]["links"] == [link]
    assert account.ids("/issues", parent="WEB-2") == ["1"]


def test_comments_can_be_found(account: Account, provider: Any) -> None:
    provider.comment("1", "91", "Waiting for the supplier")
    provider.now += timedelta(minutes=5)
    provider.comment("2", "92", "Ordered", author={"accountId": "ANA", "displayName": "Ana Ruiz"})
    account.connect()
    assert account.ids("/comments") == ["91", "92"]
    assert account.ids("/comments", sort="-created") == ["92", "91"]
    assert account.ids("/comments", issue="web-1") == ["91"]
    assert account.ids("/comments", project="OPS") == ["92"]
    assert account.ids("/comments", author="ANA") == ["92"]
    assert account.ids("/comments", q="supplier") == ["91"]
    assert account.read("/comments/91")["authorName"] == "Ben Okafor"


def test_projects_and_sprints_can_be_found(account: Account, provider: Any) -> None:
    provider.add_sprint(38, "Sprint 13", "future")
    account.connect()
    assert account.ids("/projects", q="website") == ["100"]
    assert account.read("/projects/100")["key"] == "WEB"
    assert account.ids("/sprints") == ["37", "38"]
    assert account.ids("/sprints", state="active") == ["37"]
    assert account.ids("/sprints", board="5", q="13") == ["38"]
    assert account.read("/sprints/37")["goal"] == "Launch"


@pytest.mark.parametrize("path", ["/projects/9", "/issues/9", "/issues/WEB-9", "/comments/9", "/sprints/9"])
def test_what_is_not_stored_is_not_found(account: Account, path: str) -> None:
    account.connect()
    assert account.refused(path, 404)["code"] == "not_found"


def test_a_live_read_shows_the_state_now(account: Account, provider: Any) -> None:
    account.connect()
    provider.set_status("1", "Done")
    provider.change("1", customfield_1=8)
    live = account.read("/issues/WEB-1", live=True)
    assert (live["status"], live["customFields"][0]["value"], live["sprintIds"]) == ("Done", "8", ["37"])
    assert account.read("/issues/WEB-1")["status"] == "To Do", "a live read stores nothing"
    provider.delete("1")
    assert account.refused("/issues/WEB-1", 404, live=True)["code"] == "not_found"


def test_a_live_read_cannot_reach_past_the_form(account: Account, provider: Any) -> None:
    account.connect(projects="WEB")
    provider.calls.clear()
    assert account.refused("/issues/OPS-1", 404, live=True)["code"] == "not_found"
    assert account.refused("/issues/2", 404, live=True)["code"] == "not_found"
    assert provider.calls == []
    provider.move("1", "OPS-7")
    assert "not synced" in account.refused("/issues/1", 404, live=True)["message"]


@pytest.mark.parametrize(
    ("headers", "expected"), [({"Retry-After": "42"}, "42"), ({}, "60"), ({"Retry-After": "soon"}, "60")]
)
def test_a_provider_limit(
    account: Account, provider: Any, waits: list[float], headers: dict[str, str], expected: str
) -> None:
    account.connect()
    provider.answer("/issue/1", 429, headers={**headers, "X-RateLimit-Reset": "2026-01-05T12:01:00Z"})
    response = account.call("/issues/1", live=True)
    assert (response.status_code, response.headers["Retry-After"]) == (429, expected)
    error = response.json()["error"]
    assert error["code"] == "rate_limited"
    assert error["request_id"] and error["hint"]
    assert waits == [], "the caller is told to wait"


def test_a_short_limit_is_waited_for(account: Account, provider: Any, waits: list[float]) -> None:
    account.connect()
    provider.answer("/issue/1", 429, headers={"Retry-After": "2"})
    assert account.read("/issues/1", live=True)["id"] == "1"
    assert waits == [2.0]


def test_a_revoked_or_expired_token(account: Account, provider: Any) -> None:
    account.connect()
    provider.login = "another"
    error = account.refused("/issues/1", 409, live=True)
    assert error["code"] == "integration_disconnected"
    assert "Create a new API token" in error["hint"]
    assert account.read("/issues/1")["id"] == "1", "stored records can still be read"


def test_a_missing_scope(account: Account, provider: Any) -> None:
    account.connect()
    provider.scopes.discard("read:jira-work")
    error = account.refused("/issues/1", 403, live=True)
    assert error["code"] == "provider_scope_missing"
    assert error["details"] == {"missing_scope": "read:jira-work"}


def test_a_provider_that_does_not_answer(account: Account, provider: Any, waits: list[float]) -> None:
    account.connect()
    for _try in range(4):
        provider.answer("/issue/1", 503)
    assert account.refused("/issues/1", 503, live=True)["code"] == "service_unavailable"
    assert waits == [1.0, 2.0, 4.0]


def test_a_key_without_read_is_refused(account: Account) -> None:
    from key_auth import bearer

    account.connect()
    headers = bearer(account.api.create_key("manage only", ("manage",)))
    response = account.api.anonymous.get(f"/jira-integration/{account.id}/issues", headers=headers)
    assert response.status_code == 403
