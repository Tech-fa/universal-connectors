from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from fakes.github import TOKEN, FakeGitHub

from github.helpers import NOW, Account, pass_time, real_time


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Octo-Org/Website", ["octo-org/website"]),
        ("a/b, c/d;e/f\n g/h", ["a/b", "c/d", "e/f", "g/h"]),
        ("a/b A/B", ["a/b"]),
        ("https://github.com/octo-org/site.js/issues/4", ["octo-org/site.js"]),
        ("https://github.com/octo-org/website.git", ["octo-org/website"]),
    ],
)
def test_the_form_takes_names_and_addresses(text: str, expected: list[str]) -> None:
    from app.connectors.github.form import chosen_repositories

    assert chosen_repositories({"repositories": text}) == (expected, [])


@pytest.mark.parametrize("text", ["website", "https://github.com.evil.example/a/b", "a/..", "a/b?x=1", "../user/repos"])
def test_other_text_is_refused_on_its_field(account: Account, provider: Any, text: str) -> None:
    account.create(repositories=text)
    problem = account.problem()
    assert problem["field"] == "repositories"
    assert "not the name of a repository" in problem["message"]
    assert provider.calls == []


def test_a_good_token_connects(account: Account, provider: Any) -> None:
    created = account.create()
    assert (created["status"], created["settings"]["token"]) == ("active", {"set": True, "last4": "c160"})
    assert len(provider.calls) == 6


def test_a_wrong_token_is_named_on_its_field(account: Account) -> None:
    account.create(token="wrong-token")
    problem = account.problem()
    assert (problem["field"], problem["message"]) == (
        "token",
        "GitHub does not accept the token. It expired or was revoked.",
    )


@pytest.mark.parametrize(
    ("missing", "named"), [("issues", "issues"), ("pulls", "pull requests"), ("releases", "releases")]
)
def test_a_missing_permission_is_named(account: Account, provider: Any, missing: str, named: str) -> None:
    provider.forbidden.add(missing)
    account.create()
    problem = account.problem()
    assert problem["field"] == "token"
    assert f"may not read the {named} of octo-org/website" in problem["message"]
    assert "Contents, Issues, Metadata and Pull requests" in problem["hint"]


def test_a_missing_permission_is_found_next_to_a_public_repository(account: Account, provider: Any) -> None:
    provider.add_repository(300, "octo-org/open", private=False)
    provider.forbidden.add("issues")
    account.create(repositories="octo-org/open octo-org/website")
    assert "issues of octo-org/website" in account.problem()["message"]


def test_repositories_that_cannot_be_read_at_all(account: Account) -> None:
    account.create(repositories="octo-org/secret")
    problem = account.problem()
    assert problem["field"] == "repositories"
    assert "octo-org/secret" in problem["message"]


def test_one_that_cannot_be_read_is_named_and_the_others_sync(account: Account) -> None:
    account.connect(repositories="octo-org/website, octo-org/secret")
    detail = account.detail()
    assert detail["status"] == "active"
    assert detail["last_error"].startswith("octo-org/secret: GitHub has no repository octo-org/secret")
    assert [item["title"] for item in account.read("/issues")["items"]] == ["Checkout fails on mobile"]


def test_the_warning_goes_away(account: Account, provider: Any) -> None:
    account.connect(repositories="octo-org/website, octo-org/secret")
    provider.add_repository(300, "octo-org/secret")
    account.sync()
    assert account.detail()["last_error"] is None
    assert len(account.ids("/repositories")) == 2


def test_a_repository_with_everything_turned_off(account: Account, provider: Any) -> None:
    provider.add_repository(300, "octo-org/docs", has_issues=False, has_pull_requests=False)
    provider.add_release("v1", "octo-org/docs")
    account.connect(repositories="octo-org/docs")
    assert account.detail()["last_error"] is None
    assert len(account.ids("/releases")) == 1


def test_an_expired_token_says_when_it_ended(account: Account, provider: Any) -> None:
    provider.expires = NOW + timedelta(days=1)
    account.connect()
    pass_time(provider, days=2)
    account.sync()
    assert "The GitHub token expired on 6 January 2026." in str(account.runs()[1]["error"])
    error = account.refused("/threads/octo-org/website/1", 409, live=True)
    assert (error["code"], error["message"]) == (
        "integration_disconnected",
        "The GitHub token expired on 6 January 2026.",
    )


def test_a_revoked_token_is_shown_and_can_be_replaced(account: Account, provider: Any) -> None:
    real_time(provider)
    account.connect()
    provider.token = "another-token"
    account.sync()
    for _try in range(6):
        account.wait(9)
    detail = account.detail()
    assert detail["status"] == "error"
    assert "expired or was revoked" in detail["last_error"]
    account.change_settings(token="another-token")
    account.wait(16)
    assert account.detail()["status"] == "active"


def test_an_outage_during_the_first_load_heals_by_itself(account: Account, provider: Any) -> None:
    real_time(provider)
    account.create()
    provider.broken["/repos"] = 502
    account.run_jobs()
    for _wait in range(8):
        account.wait(9)
    assert account.detail()["last_error"] == "GitHub did not answer."
    provider.broken.clear()
    account.wait(9)
    assert len(account.ids("/issues")) == 2
    assert account.detail()["last_error"] is None


def test_a_token_that_no_header_can_carry(account: Account, provider: Any) -> None:
    account.create(token="github_pat_abc\u2026")
    assert account.problem()["field"] == "token"
    assert provider.calls == []


def test_the_end_of_an_old_token_is_not_told_of_a_new_one(account: Account, provider: Any) -> None:
    provider.expires = NOW + timedelta(days=1)
    account.connect()
    provider.expires, provider.token = None, "second-token"
    account.change_settings(token="second-token")
    pass_time(provider, days=2)
    account.sync()
    provider.token = "third-token"
    message = account.refused("/threads/octo-org/website/1", 409, live=True)["message"]
    assert message == "GitHub does not accept the token. It expired or was revoked."


@pytest.mark.parametrize("text", ["2026-01-06 03:00:00 UTC", "2026-01-05 22:00:00 -0500"])
def test_the_end_of_a_token_in_another_time_zone(text: str) -> None:
    from app.connectors.github.client import _expiry

    answer = httpx.Response(200, headers={"GitHub-Authentication-Token-Expiration": text})
    assert _expiry(answer) == datetime(2026, 1, 6, 3, tzinfo=timezone.utc)


def test_a_token_corrected_after_the_first_load_gave_up(account: Account, provider: Any) -> None:
    """A failed full run would put the integration in error again after each good sync."""

    real_time(provider)
    account.create()
    provider.token = "another-token"
    account.run_jobs()
    for _try in range(6):
        account.wait(9)
    assert account.detail()["status"] == "error"
    # Time goes on during a sync, so a read that was asked for after another one is told apart from it.
    provider.before_answer = lambda _path: pass_time(provider, seconds=1)
    account.change_settings(token="another-token")
    for _sync in range(3):
        account.wait(16)
    issues = [query for path, query in provider.calls if path == "/repos/octo-org/ops/issues"]
    whole = [query for query in issues if "since" not in query and query["per_page"] != "1"]
    assert len(whole) == 1, "the run that replaces the failed one does not read everything again"
    provider.calls.clear()
    account.wait(16)
    assert (account.detail()["status"], account.detail()["last_error"]) == ("active", None)
    assert len(account.ids("/issues")) == 2
    newest = next(run for run in account.runs() if run["job_type"] == "github.backfill")
    assert newest["status"] == "succeeded"
    assert len(provider.paths("/user")) == 1, "only the sync runs by now"


def test_an_outage_during_a_full_resync_heals_by_itself(account: Account, provider: Any) -> None:
    real_time(provider)
    account.connect()
    provider.items[100, "issues"][10001]["labels"] = [{"name": "renamed"}]
    provider.broken["/repos"] = 502
    account.sync("full")
    for _wait in range(6):
        account.wait(9)
    assert (account.detail()["status"], account.detail()["last_error"]) == ("active", "GitHub did not answer.")
    provider.broken.clear()
    account.wait(9)
    assert (account.detail()["status"], account.detail()["last_error"]) == ("active", None)
    assert account.ids("/issues", label="renamed") == ["10001"]


def test_a_full_resync_reads_everything_after_a_failed_first_load(account: Account, provider: Any) -> None:
    real_time(provider)
    provider.now -= timedelta(hours=3)
    provider.add_issue(3, "Old")
    provider.add_pull_request(4, "Old")
    real_time(provider)
    provider.add_issue(5, "Newer")
    account.create()
    good, provider.token = provider.token, "another-token"
    account.run_jobs()
    for _try in range(6):
        account.wait(9)
    provider.token = good
    for _sync in range(3):
        account.wait(16)
    provider.items[100, "issues"][10003]["labels"] = [{"name": "renamed"}]
    pass_time(provider, minutes=1)
    account.sync("full")
    assert account.ids("/issues", label="renamed") == ["10003"]


def test_every_failure_is_named(account: Account, provider: Any) -> None:
    account.connect()
    provider.forbidden |= {"issues", "releases"}
    account.sync()
    text = account.detail()["last_error"]
    assert "may not read the issues" in text
    assert "may not read the releases" in text
    warning = account.detail()["last_test"]["warnings"][0]
    assert warning["hint"].count("Create a new fine-grained token") == 1


def test_nothing_but_reads_is_sent_and_only_to_the_api(account: Account, provider: Any) -> None:
    account.connect()
    account.sync("full")
    account.read("/threads/octo-org/website/2", live=True)
    assert provider.methods == {"GET"}
    assert provider.tokens == {TOKEN}


@pytest.mark.parametrize("header", ["Location", "Link"])
def test_the_token_follows_no_link_to_another_address(account: Account, provider: Any, header: str) -> None:
    other = FakeGitHub(NOW).start()
    try:
        account.connect()
        address = f"{other.base_url}/repos/octo-org/website/issues"
        if header == "Location":
            provider.answer("/issues/comments", 302, {}, {"Location": address})
        else:
            provider.answer("/issues/comments", 200, [], {"Link": f'<{address}>; rel="next"'})
        account.sync()
        assert other.calls == []
        assert "GitHub did not answer" in account.detail()["last_error"]
    finally:
        other.stop()
