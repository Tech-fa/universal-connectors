from __future__ import annotations

from typing import Any

import pytest
from fakes.github import OPS, WEB

from github.helpers import Account, pass_time, real_time


def test_pull_requests_are_not_stored_as_issues(account: Account) -> None:
    account.connect()
    issues = account.read("/issues", repository=WEB)["items"]
    pull_requests = account.read("/pull-requests")["items"]
    assert [(item["number"], item["title"]) for item in issues] == [(1, "Checkout fails on mobile")]
    assert [(item["number"], item["title"]) for item in pull_requests] == [(2, "Fix the checkout")]


def test_a_sync_without_changes_uses_none_of_the_limit(account: Account, provider: Any) -> None:
    provider.comment(1, "Hello")
    provider.comment(2, "Look here", review=True)
    provider.add_release("v1")
    account.connect()
    account.sync()
    pass_time(provider, minutes=15)
    provider.counted = 0
    provider.calls.clear()
    account.sync()
    assert len(provider.calls) == 13
    assert provider.counted == 3, "only the account and the two repositories"


def test_changes_are_found(account: Account, provider: Any) -> None:
    issue = provider.add_issue(3, "Old title")
    account.connect()
    account.sync()
    pass_time(provider, minutes=15)
    provider.change(issue, title="New title", state="closed", closed_at=provider.time(), state_reason="completed")
    pull_request = next(iter(provider.items[100, "pulls"].values()))
    provider.change(pull_request, state="closed", merged_at=provider.time())
    provider.add_issue(4, "Another")
    provider.add_release("v2")
    first = provider.comment(4, "First")
    account.sync()
    found = {item["number"]: item for item in account.read("/issues", repository=WEB)["items"]}
    assert (found[3]["title"], found[3]["state"], found[3]["stateReason"]) == ("New title", "closed", "completed")
    assert found[4]["title"] == "Another"
    assert account.read("/pull-requests")["items"][0]["state"] == "merged"
    assert [item["tag"] for item in account.read("/releases")["items"]] == ["v2"]
    pass_time(provider, minutes=15)
    provider.change(first, body="First, corrected")
    account.sync()
    assert account.read("/comments")["items"][0]["body"] == "First, corrected"


def test_a_change_that_shows_up_late_is_found(account: Account, provider: Any) -> None:
    late = provider.add_issue(3, "Late")
    account.connect()
    pass_time(provider, minutes=15)
    provider.items[100, "issues"].pop(late["id"])
    provider.change(late, title="Late change")
    pass_time(provider, minutes=1)
    provider.add_issue(4, "On time")
    account.sync()
    provider.items[100, "issues"][late["id"]] = late
    account.sync()
    assert "Late change" in {item["title"] for item in account.read("/issues")["items"]}


def test_comments_past_the_last_page_are_read(account: Account, provider: Any) -> None:
    """GitHub ends the pages of comments at a number, without a word that there are more."""

    provider.page_size, provider.most_pages = 5, 2
    for number in range(37):
        provider.comment(1, f"Comment {number}")
        pass_time(provider, seconds=1)
    account.connect()
    assert len(account.ids("/comments")) == 37


@pytest.mark.parametrize("name", ["issues", "comments"])
def test_many_changes_in_one_second_are_all_read(account: Account, provider: Any, name: str) -> None:
    provider.page_size = 5
    for number in range(10, 33):
        provider.add_issue(number, "Imported") if name == "issues" else provider.comment(1, "Imported")
    account.connect()
    assert len(account.ids(f"/{name}")) == (25 if name == "issues" else 23)


def test_many_changes_between_two_syncs_are_all_read(account: Account, provider: Any) -> None:
    account.connect()
    provider.page_size = 5
    pass_time(provider, minutes=15)
    for number in range(10, 33):
        pass_time(provider, seconds=1)
        provider.add_issue(number, "New")
        provider.add_pull_request(number + 100, "New")
        provider.comment(number, "New")
    account.sync()
    assert len(account.ids("/issues", q="New")) == 23
    assert len(account.ids("/pull-requests", q="New")) == 23
    assert len(account.ids("/comments")) == 23


def test_a_first_load_that_a_limit_stopped_goes_on_from_there(account: Account, provider: Any) -> None:
    real_time(provider)
    pass_time(provider, hours=-2)
    provider.page_size = 5
    for number in range(10, 60):
        pass_time(provider, minutes=1)
        provider.add_issue(number, "Many")
        provider.add_pull_request(number + 100, "Many")
    real_time(provider)
    account.create()
    provider.calls_left = 20
    account.run_jobs()
    stored = len(account.ids("/issues"))
    assert 0 < stored < 52
    provider.calls_left = None
    first = len(provider.calls)
    account.wait(29)
    assert len(provider.calls) == first, "GitHub asked for 30 minutes"
    account.wait(2)
    assert (len(account.ids("/issues")), len(account.ids("/pull-requests"))) == (52, 51)
    issue_calls = provider.paths(f"/repos/{WEB}/issues")
    assert len(issue_calls) < 45, "it did not start again"


def test_a_change_during_the_first_load_is_not_missed(account: Account, provider: Any) -> None:
    provider.page_size = 2
    issues = []
    for number in range(10, 20):
        pass_time(provider, seconds=1)
        issues.append(provider.add_issue(number, "Old"))
        provider.add_pull_request(number + 100, "Old")
    pull_request = provider.items[100, "pulls"][100110]

    def change(path: str) -> None:
        if len(provider.paths("/pulls")) == 4:
            provider.before_answer = None
            pass_time(provider, minutes=1)
            provider.change(issues[0], title="New")
            provider.change(pull_request, title="New")

    provider.before_answer = change
    account.connect()
    account.sync()
    assert len(account.ids("/issues", q="New")) == 1
    assert len(account.ids("/pull-requests", q="New")) == 1


def test_what_was_deleted_is_removed_within_a_day(account: Account, provider: Any) -> None:
    issue = provider.add_issue(3, "Spam")
    provider.comment(3, "On the spam")
    pass_time(provider, minutes=1)
    comment, kept = provider.comment(1, "Wrong"), provider.comment(1, "Right")
    review = provider.comment(2, "Wrong", review=True)
    release = provider.add_release("v1")
    provider.add_release("v2")
    account.connect()
    account.watch()
    for item in (issue, comment, review, release):
        provider.remove(item)
    provider.items[100, "issues/comments"] = {kept["id"]: kept}
    pass_time(provider, hours=23)
    account.sync()
    assert len(account.ids("/issues")) == 3
    pass_time(provider, hours=2)
    account.sync()
    assert account.ids("/issues", q="Spam") == []
    assert account.ids("/comments") == [f"comment-{kept['id']}"]
    assert [item["tag"] for item in account.read("/releases")["items"]] == ["v2"]
    assert {event for event, _id in account.notices()} == {"record.deleted"}, "a daily read is news"
    assert len(account.notices()) == 4


def test_an_issue_that_moves_to_another_repository_is_stored_once(account: Account, provider: Any) -> None:
    account.connect()
    pass_time(provider, days=1, minutes=1)
    provider.transfer(1, WEB, OPS)
    account.sync()
    found = [(item["repository"], item["number"]) for item in account.read("/issues", q="checkout")["items"]]
    assert found == [(OPS, 501)]


@pytest.mark.parametrize(
    ("match", "body"),
    [("/issues", {}), ("/issues", b"<html>"), ("/issues/comments", {}), ("/pulls", None), ("/releases", {})],
)
def test_a_broken_answer_deletes_nothing(account: Account, provider: Any, match: str, body: Any) -> None:
    provider.comment(1, "Hello")
    provider.add_release("v1")
    account.connect(repositories=WEB)
    pass_time(provider, days=2)
    for _try in range(4):
        provider.answer(f"website{match}", 200 if body is not None else 500, body)
    account.sync()
    assert "GitHub did not answer" in account.detail()["last_error"]
    for name in ("issues", "comments", "pull-requests", "releases"):
        assert len(account.ids(f"/{name}")) == 1, name


def test_a_record_that_is_missing_from_a_page_is_asked_for_first(account: Account, provider: Any) -> None:
    account.connect()
    pass_time(provider, days=2)
    provider.answer(f"/repos/{WEB}/issues", 200, [])
    account.sync()
    assert len(account.ids("/issues", repository=WEB)) == 1


def test_a_full_resync_reads_everything_again(account: Account, provider: Any) -> None:
    pass_time(provider, minutes=10)
    provider.add_issue(3)
    provider.add_pull_request(4)
    account.connect()
    account.sync("full")
    pass_time(provider, minutes=1)
    provider.items[100, "issues"][10001]["labels"] = [{"name": "renamed"}]
    provider.items[100, "pulls"][100002]["labels"] = [{"name": "renamed"}]
    account.sync()
    assert account.ids("/issues", label="renamed") == []
    account.sync("full")
    assert account.ids("/issues", label="renamed") == ["10001"]
    assert account.ids("/pull-requests", label="renamed") == ["100002"]


def test_a_list_that_fails_in_a_full_resync_is_read_in_full_later(account: Account, provider: Any) -> None:
    pass_time(provider, minutes=10)
    provider.page_size = 2
    for number in range(4, 10):
        provider.add_pull_request(number)
    account.connect()
    pass_time(provider, minutes=10)
    provider.items[100, "pulls"][100002]["labels"] = [{"name": "renamed"}]
    provider.broken["/pulls"] = 500
    account.sync("full")
    provider.broken.clear()
    account.sync()
    assert account.ids("/pull-requests", label="renamed") == ["100002"]


def test_a_full_resync_does_not_go_on_from_an_older_read(account: Account, provider: Any) -> None:
    provider.page_size = 5
    for number in range(10, 40):
        pass_time(provider, seconds=10)
        provider.add_issue(number, "Many")
    account.connect(repositories=WEB)
    account.sync("full")
    pass_time(provider, days=1, minutes=1)

    def fail(path: str) -> None:
        from_the_start = [query for path, query in provider.calls if path.endswith("/issues") and "since" not in query]
        if from_the_start and provider.calls[-1][1].get("since", "") > "2026-01-05T12:03:00Z":
            provider.broken[f"{WEB}/issues"] = 500

    provider.calls.clear()
    provider.before_answer = fail
    account.sync()
    assert "did not answer" in account.detail()["last_error"], "the daily read stopped halfway"
    provider.before_answer = None
    provider.broken.clear()
    provider.items[100, "issues"][10001]["labels"] = [{"name": "renamed"}]
    pass_time(provider, minutes=1)
    account.sync("full")
    assert account.ids("/issues", label="renamed") == ["10001"]


def test_a_renamed_repository_keeps_its_records(account: Account, provider: Any) -> None:
    provider.comment(1, "Hello")
    account.connect()
    account.watch()
    provider.rename(WEB, "octo-org/shop")
    pass_time(provider, minutes=15)
    account.sync()
    assert account.read("/issues/10001")["repository"] == "octo-org/shop"
    assert account.read("/pull-requests/100002")["repository"] == "octo-org/shop"
    assert account.read("/comments")["items"][0]["repository"] == "octo-org/shop"
    assert len(account.ids("/repositories")) == 2
    assert account.notices() == []
    provider.calls.clear()
    account.sync()
    assert all("since" in query for path, query in provider.calls if path.endswith("/issues"))


def test_a_repository_that_leaves_the_form_is_removed(account: Account, provider: Any) -> None:
    for repository in (WEB, OPS):
        provider.comment(1, "Hello", repository)
        provider.add_release("v1", repository)
    account.connect()
    account.change_settings(repositories=WEB)
    account.sync()
    for name in ("issues", "pull-requests", "comments", "releases"):
        assert {item["repository"] for item in account.read(f"/{name}")["items"]} == {WEB}, name
    assert account.ids("/repositories") == ["100"]
    account.change_settings(repositories=f"{WEB} {OPS}")
    account.sync()
    assert len(account.ids("/issues", repository=OPS)) == 1


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_a_repository_that_cannot_be_read_any_more_stays(account: Account, provider: Any, mode: str) -> None:
    account.connect()
    provider.broken[f"/repos/{OPS}"] = 404
    pass_time(provider, days=2)
    account.sync(mode)
    assert OPS in account.detail()["last_error"]
    assert len(account.ids("/issues", repository=OPS)) == 1


def test_no_repository_at_all_is_a_failure(account: Account, provider: Any) -> None:
    account.connect()
    provider.broken["/repos/"] = 404
    account.sync("full")
    assert account.runs()[1]["status"] == "failed"
    assert len(account.ids("/issues")) == 2


def test_a_permission_that_is_missing_later_does_not_stop_the_rest(account: Account, provider: Any) -> None:
    account.connect()
    provider.forbidden.add("releases")
    provider.add_issue(5, "New")
    account.sync()
    assert "may not read the releases of octo-org/website" in account.detail()["last_error"]
    assert len(account.ids("/issues", q="New")) == 1


def test_a_list_that_fails_is_read_in_the_next_sync(account: Account, provider: Any) -> None:
    account.connect()
    for _try in range(4):
        provider.answer(f"/repos/{WEB}/issues", 500)
    pass_time(provider, minutes=15)
    provider.add_issue(5, "New")
    account.sync()
    assert account.ids("/issues", q="New") == []
    account.sync()
    assert len(account.ids("/issues", q="New")) == 1


def test_issues_that_are_turned_off_are_removed_and_come_back(account: Account, provider: Any) -> None:
    account.connect()
    provider.repositories[WEB].update(has_issues=False, has_pull_requests=False)
    account.sync()
    assert account.detail()["last_error"] is None
    assert account.ids("/issues", repository=WEB) == account.ids("/pull-requests") == []
    provider.repositories[WEB].update(has_issues=True, has_pull_requests=True)
    account.sync()
    assert len(account.ids("/issues", repository=WEB)) == len(account.ids("/pull-requests")) == 1


@pytest.mark.parametrize(
    ("status", "headers", "minutes"),
    [
        (429, {"Retry-After": "300"}, 5),
        (403, {"Retry-After": "300"}, 5),
        (403, {}, 1),
    ],
)
def test_a_sync_waits_as_long_as_github_asks(
    account: Account, provider: Any, status: int, headers: dict[str, str], minutes: int
) -> None:
    real_time(provider)
    account.connect()
    provider.answer("/user", status, {"message": "You have exceeded a secondary rate limit."}, headers)
    account.sync()
    assert "GitHub rate-limited the sync." in [run["error"] for run in account.runs()]
    provider.calls.clear()
    if minutes > 1:
        account.wait(minutes - 1)
        assert provider.calls == []
    account.wait(2)
    assert provider.calls != []


def test_the_first_load_sends_no_webhooks_and_a_change_does(account: Account, provider: Any) -> None:
    account.create()
    account.watch()
    account.run_jobs()
    assert account.notices() == []
    pass_time(provider, minutes=15)
    provider.change(provider.items[100, "issues"][10001], title="New")
    provider.add_repository(300, "octo-org/new")
    provider.add_issue(1, "In the new one", "octo-org/new")
    account.change_settings(repositories=f"{WEB} {OPS} octo-org/new")
    account.sync()
    assert account.notices() == [("record.updated", "10001")]


def test_a_page_to_go_on_from_that_is_refused_starts_again(account: Account, provider: Any) -> None:
    provider.page_size = 2
    for number in range(10, 20):
        pass_time(provider, seconds=1)
        provider.add_pull_request(number, "Many")

    def refuse(path: str) -> None:
        # The link stops working for good. A new read gets other links.
        pages = [query.get("page", "1") for path, query in provider.calls if path.endswith("/pulls")]
        if path.endswith("/pulls") and pages[-1] == "4" and pages.count("1") == 2:  # The first is the test.
            provider.answer("/pulls", 422, {"message": "Pagination is limited for this resource."})

    provider.before_answer = refuse
    account.connect(repositories=WEB)
    assert "Pagination is limited" in account.detail()["last_error"]
    account.sync()
    assert len(account.ids("/pull-requests")) == 11
    assert account.detail()["last_error"] is None


def test_a_read_of_pull_requests_goes_on_after_a_limit(account: Account, provider: Any) -> None:
    real_time(provider)
    provider.page_size = 2
    for number in range(10, 50):
        provider.add_pull_request(number, "Many")
    provider.items[100, "issues"].clear()
    account.create(repositories=WEB)
    provider.calls.clear()
    provider.calls_left = 12
    account.run_jobs()
    assert 0 < len(account.ids("/pull-requests")) < 41
    provider.calls_left = None
    account.wait(31)
    assert len(account.ids("/pull-requests")) == 41
    pages = [query.get("page", "1") for path, query in provider.calls if path.endswith("/pulls")]
    assert pages.count("2") == 1


def test_a_full_resync_starts_again_after_an_unfinished_read_of_changes(account: Account, provider: Any) -> None:
    provider.page_size = 2
    for number in range(10, 30):
        pass_time(provider, minutes=5)
        provider.add_pull_request(number, "Many")
    account.connect(repositories=WEB)
    pass_time(provider, minutes=5)
    for number in range(10, 30):
        provider.change(provider.items[100, "pulls"][100000 + number], title="Changed")

    def fail(path: str) -> None:
        if len(provider.paths("/pulls")) >= 5:
            provider.broken["/pulls"] = 500

    provider.calls.clear()
    provider.before_answer = fail
    account.sync()
    provider.before_answer = None
    provider.broken.clear()
    provider.items[100, "pulls"][100029]["labels"] = [{"name": "renamed"}]
    account.sync("full")
    assert account.ids("/pull-requests", label="renamed") == ["100029"]
    assert len(account.ids("/pull-requests", q="Changed")) == 20


def test_a_sync_that_can_read_no_list_fails(account: Account, provider: Any) -> None:
    account.connect(repositories=WEB)
    provider.broken[f"{WEB}/"] = 500
    account.sync()
    assert account.runs()[0]["status"] == "queued"
    assert (account.runs()[1]["status"], account.runs()[1]["error"]) == ("failed", "GitHub did not answer.")


def singles(provider: Any) -> list[str]:
    """The calls that asked for one issue or pull request."""

    return [path for path in provider.paths("/issues/") if path.rsplit("/", 1)[1].isdigit()]


def test_an_issue_that_becomes_a_pull_request_is_stored_once(account: Account, provider: Any) -> None:
    provider.add_issue(7, "Now a change")
    provider.comment(7, "Hello")
    account.connect()
    pass_time(provider, minutes=15)
    provider.add_pull_request(7, "Now a change")
    account.sync()
    assert account.ids("/issues", q="change") == []
    thread = account.read("/threads/octo-org/website/7")
    assert (thread["type"], [item["body"] for item in thread["comments"]]) == ("pull_request", ["Hello"])


def test_an_issue_that_turns_out_to_be_a_pull_request_loses_no_comments(account: Account, provider: Any) -> None:
    provider.add_issue(7, "Now a change")
    provider.comment(7, "Hello")
    account.connect(repositories=WEB)
    pass_time(provider, days=2)
    provider.add_pull_request(7, "Now a change")
    for _read in range(3):  # The changes of issues and of comments, and all issues.
        provider.answer(f"/repos/{WEB}/issues", 200, [])
    account.sync()
    assert f"/repos/{WEB}/issues/7" in singles(provider)
    assert account.ids("/issues", q="change") == []
    assert len(account.ids("/comments", number=7, repository=WEB)) == 1


def test_changed_issues_are_not_asked_for_one_by_one(account: Account, provider: Any) -> None:
    provider.page_size = 5
    for number in range(10, 50):
        pass_time(provider, seconds=1)
        provider.add_issue(number, "Old")
    account.connect(repositories=WEB)
    assert singles(provider) == []
    for mode in ("incremental", "full"):
        pass_time(provider, days=1, minutes=1)
        for number in range(10, 50):
            pass_time(provider, seconds=1)
            provider.change(provider.items[100, "issues"][10000 + number], title=mode)
        account.sync(mode)
        assert singles(provider) == [], mode
        assert len(account.ids("/issues", q=mode)) == 40


def test_issues_of_one_second_are_not_asked_for_one_by_one(account: Account, provider: Any) -> None:
    provider.page_size = 5
    for number in range(10, 60):
        provider.add_issue(number, "Imported")
    account.connect(repositories=WEB)
    provider.remove(provider.items[100, "issues"][10033])
    pass_time(provider, days=2)
    account.sync()
    assert singles(provider) == [f"/repos/{WEB}/issues/33"]
    assert len(account.ids("/issues", q="Imported")) == 49


def test_many_deleted_issues_are_removed_across_limits(account: Account, provider: Any) -> None:
    real_time(provider)
    pass_time(provider, hours=-50)
    for number in range(10, 50):
        provider.add_issue(number, "Spam")
    account.connect(repositories=WEB)
    real_time(provider)
    for number in range(10, 50):
        provider.remove(provider.items[100, "issues"][10000 + number])
    left = []
    for _hour in range(5):
        provider.calls_left = 20
        account.wait(61)
        left.append(len(account.ids("/issues")))
    assert left[-1] == 1, left
    assert left[0] > left[1] > left[2]


def test_a_record_that_github_cannot_answer_for_stays(account: Account, provider: Any) -> None:
    account.connect()
    pass_time(provider, days=2)
    provider.broken["/website/issues/1"] = 500
    for _read in range(3):  # The changes of issues and of comments, and all issues.
        provider.answer(f"/repos/{WEB}/issues", 200, [])
    account.sync()
    assert len(singles(provider)) == 4, "asked with 3 more tries"
    assert len(account.ids("/issues", repository=WEB)) == 1


def test_a_daily_read_does_not_hold_back_other_changes(account: Account, provider: Any) -> None:
    real_time(provider)
    pass_time(provider, hours=-50)
    provider.page_size = 5
    for number in range(10, 60):
        pass_time(provider, minutes=1)
        provider.add_issue(number, "Old")
    account.connect()
    real_time(provider)
    provider.add_issue(9, "Urgent", OPS)
    provider.calls_left = 16
    account.sync()
    assert account.runs()[0]["status"] == "queued", "the limit was reached"
    assert len(account.ids("/issues", q="Urgent")) == 1


def test_an_outage_after_the_form_got_the_new_name_deletes_nothing(account: Account, provider: Any) -> None:
    account.connect()
    provider.rename(WEB, "octo-org/shop")
    pass_time(provider, minutes=15)
    account.sync()
    account.change_settings(repositories=f"octo-org/shop {OPS}")
    for status in (503, 404):
        provider.broken["/repos/octo-org/shop"] = status
        account.sync()
        assert len(account.ids("/pull-requests")) == 1


def test_an_outage_right_after_a_form_change_deletes_nothing(account: Account, provider: Any) -> None:
    account.connect()
    provider.rename(WEB, "octo-org/shop")
    account.change_settings(repositories=f"octo-org/shop {OPS}")
    provider.broken["/repos/octo-org/shop"] = 503
    account.sync()
    assert len(account.ids("/pull-requests")) == 1


def test_pull_requests_turned_off_during_a_read_are_all_there_later(account: Account, provider: Any) -> None:
    provider.page_size = 2
    for number in range(10, 20):
        pass_time(provider, seconds=1)
        provider.add_pull_request(number, "Many")

    def fail(path: str) -> None:
        if len(provider.paths("/pulls")) >= 4:
            provider.broken["/pulls"] = 500

    provider.before_answer = fail
    account.connect(repositories=WEB)
    provider.before_answer = None
    provider.broken.clear()
    provider.repositories[WEB]["has_pull_requests"] = False
    account.sync()
    assert account.ids("/pull-requests") == []
    provider.repositories[WEB]["has_pull_requests"] = True
    account.sync()
    assert len(account.ids("/pull-requests")) == 11


def test_comments_go_when_nothing_can_be_discussed(account: Account, provider: Any) -> None:
    provider.comment(1, "Hello")
    account.connect(repositories=WEB)
    provider.repositories[WEB].update(has_issues=False, has_pull_requests=False)
    account.sync()
    assert account.ids("/comments") == []
    provider.repositories[WEB].update(has_issues=True, has_pull_requests=True)
    account.sync()
    assert len(account.ids("/comments")) == 1


def test_a_change_of_an_old_pull_request_reads_only_the_first_pages(account: Account, provider: Any) -> None:
    provider.page_size = 2
    for number in range(10, 20):
        pass_time(provider, minutes=5)
        provider.add_pull_request(number, "Newer")
    account.connect(repositories=WEB)
    pass_time(provider, minutes=15)
    provider.change(provider.items[100, "pulls"][100002], title="Old one, changed")
    provider.calls.clear()
    account.sync()
    assert len(account.ids("/pull-requests", q="changed")) == 1
    assert len([path for path in provider.paths("/pulls") if not path.endswith("comments")]) == 2


def test_releases_on_later_pages(account: Account, provider: Any) -> None:
    provider.page_size = 2
    releases = [provider.add_release(f"v{number}") for number in range(7)]
    account.connect()
    assert len(account.ids("/releases")) == 7
    provider.remove(releases[0])
    pass_time(provider, days=1, minutes=1)
    account.sync()
    assert len(account.ids("/releases")) == 6
