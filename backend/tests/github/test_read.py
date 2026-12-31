from __future__ import annotations

from typing import Any

import pytest
from fakes.github import OPS, WEB

from github.helpers import Account, pass_time


@pytest.fixture
def filled(account: Account, provider: Any) -> Account:
    pass_time(provider, hours=1)
    provider.add_issue(
        3,
        "Payment is slow",
        labels=[{"name": "Bug"}, {"name": "shop"}],
        assignees=[{"login": "Hubot"}],
        user={"login": "Ana-R"},
        milestone={"title": "2.4"},
        type={"name": "Bug"},
        state="closed",
    )
    provider.add_pull_request(
        4, "Speed up", requested_reviewers=[{"login": "Hubot"}], state="closed", merged_at=provider.time()
    )
    provider.add_pull_request(5, "Dropped", state="closed")
    return account.connect()


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, [3, 1, 1]),
        ({"repository": "Octo-Org/Website"}, [3, 1]),
        ({"repository": "200"}, [1]),
        ({"state": "open"}, [1, 1]),
        ({"state": "closed"}, [3]),
        ({"label": "Bug"}, [3]),
        ({"label": "Bu"}, []),
        ({"author": "@ana-r"}, [3]),
        ({"assignee": "HUBOT"}, [3]),
        ({"milestone": "2.4"}, [3]),
        ({"milestone": "none"}, [1, 1]),
        ({"type": "Bug"}, [3]),
        ({"updated_after": "2026-01-05T13:00:00Z"}, [3]),
        ({"updated_before": "2026-01-05T13:00:00Z"}, [1, 1]),
        ({"q": "payment"}, [3]),
        ({"sort": "created", "repository": WEB}, [1, 3]),
    ],
)
def test_issue_filters(filled: Account, filters: dict[str, str], expected: list[int]) -> None:
    assert [item["number"] for item in filled.read("/issues", **filters)["items"]] == expected


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, {2, 4, 5}),
        ({"state": "merged"}, {4}),
        ({"state": "closed"}, {5}),
        ({"state": "open"}, {2}),
        ({"reviewer": "hubot"}, {4}),
        ({"repository": OPS}, set()),
    ],
)
def test_pull_request_filters(filled: Account, filters: dict[str, str], expected: set[int]) -> None:
    assert {item["number"] for item in filled.read("/pull-requests", **filters)["items"]} == expected


@pytest.mark.parametrize(
    ("path", "status", "params"),
    [
        ("/issues", 400, {"colour": "red"}),
        ("/issues", 400, {"updated_after": "yesterday"}),
        ("/issues", 404, {"repository": "octo-org/none"}),
        ("/issues", 422, {"state": "merged"}),
        ("/comments", 400, {"number": "1"}),
        ("/comments", 400, {"author": "a\x00b"}),
        ("/issues/77", 404, {}),
        ("/threads/octo-org/website/77", 404, {}),
        ("/threads/octo-org/none/1", 404, {"live": "true"}),
        ("/threads/octo-org/website/77", 404, {"live": "true"}),
    ],
)
def test_mistakes_are_refused(filled: Account, path: str, status: int, params: dict[str, str]) -> None:
    filled.refused(path, status, **params)


@pytest.mark.parametrize("live", [False, True])
def test_a_thread_has_the_issue_or_pull_request_with_its_comments(
    account: Account, provider: Any, live: bool
) -> None:
    provider.comment(2, "First")
    provider.comment(1, "Elsewhere")
    provider.comment(1, "In another repository", OPS)
    pass_time(provider, minutes=1)
    provider.comment(2, "On a line", review=True)
    account.connect()
    thread = account.read("/threads/Octo-Org/Website/2", live=live)
    assert (thread["type"], thread["issue"], thread["pullRequest"]["title"]) == (
        "pull_request",
        None,
        "Fix the checkout",
    )
    found = [(item["body"], item["kind"], item["path"]) for item in thread["comments"]]
    assert found == [("First", "comment", ""), ("On a line", "review_comment", "shop.py")]
    assert thread["hasMoreComments"] is False
    thread = account.read("/threads/octo-org/website/1", live=live)
    assert (thread["type"], thread["issue"]["number"], thread["pullRequest"]) == ("issue", 1, None)
    assert [item["body"] for item in thread["comments"]] == ["Elsewhere"]


def test_a_live_read_shows_what_is_true_now(account: Account, provider: Any) -> None:
    account.connect()
    provider.change(provider.items[100, "issues"][10001], title="Changed")
    provider.rename(WEB, "octo-org/shop")
    assert account.read("/threads/octo-org/website/1")["issue"]["title"] == "Checkout fails on mobile"
    assert account.read("/threads/octo-org/website/1", live=True)["issue"]["title"] == "Changed"


def test_a_name_from_before_works_on_the_form(account: Account, provider: Any) -> None:
    provider.rename(WEB, "Octo-Org/Shop")
    account.connect()
    for live in (False, True):
        assert account.read("/threads/octo-org/SHOP/1", live=live)["issue"]["number"] == 1
    assert len(account.ids("/issues", repository="octo-org/shop")) == 1


def test_a_live_read_does_not_follow_an_issue_to_another_repository(account: Account, provider: Any) -> None:
    account.connect(repositories=WEB)
    provider.transfer(1, WEB, OPS)
    assert "any more" in account.refused("/threads/octo-org/website/1", 404, live=True)["message"]


def test_a_live_read_ends_where_the_form_does(account: Account, provider: Any) -> None:
    account.connect()
    account.change_settings(repositories=WEB)
    provider.calls.clear()
    account.refused("/threads/octo-org/ops/1", 404, live=True)
    assert provider.calls == []


def test_a_live_read_of_a_long_discussion_reads_no_more_than_it_returns(account: Account, provider: Any) -> None:
    for number in range(900):
        provider.comment(1, f"Comment {number}")
    account.connect(repositories=WEB)
    provider.calls.clear()
    thread = account.read("/threads/octo-org/website/1", live=True)
    assert (len(thread["comments"]), thread["hasMoreComments"]) == (500, True)
    assert len(provider.paths("/comments")) == 6


def test_drafts_come_first(account: Account, provider: Any) -> None:
    provider.add_release("v1")
    provider.add_release("v2", draft=True, published_at=None)
    account.connect()
    assert [item["tag"] for item in account.read("/releases")["items"]] == ["v2", "v1"]


def test_a_long_discussion_says_that_there_is_more(account: Account, provider: Any) -> None:
    for number in range(501):
        provider.comment(1, f"Comment {number}")
    account.connect()
    thread = account.read("/threads/octo-org/website/1")
    assert (len(thread["comments"]), thread["hasMoreComments"]) == (500, True)


@pytest.mark.parametrize(
    ("answer", "headers", "status", "code"),
    [
        (429, {"Retry-After": "90"}, 429, "rate_limited"),
        (403, {"Retry-After": "90"}, 429, "rate_limited"),
        (401, {}, 409, "integration_disconnected"),
        (403, {}, 403, "provider_scope_missing"),
        (422, {}, 400, "invalid_request"),
    ],
)
def test_live_errors_have_the_shared_shape(
    account: Account, provider: Any, answer: int, headers: dict[str, str], status: int, code: str
) -> None:
    account.connect()
    provider.answer("/issues/1", answer, None, headers)
    response = account.call("/threads/octo-org/website/1", live=True)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    if code == "rate_limited":
        assert response.headers["Retry-After"] == "90"


def test_a_missing_permission_names_what_is_needed(account: Account, provider: Any) -> None:
    account.connect()
    provider.forbidden.add("pulls")
    error = account.refused("/threads/octo-org/website/2", 403, live=True)
    assert error["details"] == {"missing_permission": "pull_requests=read"}


def test_a_short_wait_is_waited_for(account: Account, provider: Any, waits: list[float]) -> None:
    account.connect()
    provider.answer("/issues/1", 429, None, {"Retry-After": "2"})
    provider.answer("/issues/1", 503)
    assert account.read("/threads/octo-org/website/1", live=True)["issue"]["number"] == 1
    assert waits == [2.0, 2.0]


def test_the_wait_until_the_limit_resets(account: Account, provider: Any) -> None:
    account.connect()
    provider.calls_left = 0
    response = account.call("/threads/octo-org/website/1", live=True)
    assert (response.status_code, response.headers["Retry-After"]) == (429, "1800")
