from __future__ import annotations

from typing import Any

import pytest
from fakes.jira import SITE, doc, paragraph

from jira.helpers import Account, pass_time, real_time


def test_the_first_load_stores_everything(account: Account, provider: Any) -> None:
    provider.comment("1", "91", "Waiting for the supplier")
    account.connect()
    assert account.ids("/projects") == ["200", "100"]
    assert sorted(account.ids("/issues")) == ["1", "2"]
    assert account.ids("/comments", issue="WEB-1") == ["91"]
    [sprint] = account.read("/sprints")["items"]
    assert (sprint["id"], sprint["name"], sprint["boardName"]) == ("37", "Sprint 12", "Web board")


def test_an_issue_is_stored_with_readable_values(account: Account, provider: Any) -> None:
    other = {"id": "2", "key": "OPS-1", "fields": {"summary": "Replace the server", "status": {"name": "To Do"}}}
    kind = {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"}
    provider.change(
        "1",
        description=doc(paragraph("It expires on Friday."), paragraph("Ask the supplier.")),
        assignee={"accountId": "ANA", "displayName": "Ana Ruiz", "emailAddress": "Ana@Example.com"},
        parent={"id": "9", "key": "WEB-9"},
        labels=["security"],
        components=[{"name": "Hosting"}],
        fixVersions=[{"name": "2.4"}],
        issuelinks=[{"type": kind, "inwardIssue": other}, {"type": kind, "outwardIssue": other}],
        customfield_1=5.0,
        customfield_2={"value": "Platform"},
        customfield_8="0|i0001:",
        duedate="2026-01-09",
    )
    account.connect()
    issue = account.read("/issues/WEB-1")
    link = {"id": "2", "key": "OPS-1", "summary": "Replace the server", "status": "To Do"}
    assert issue == {
        "id": "1",
        "key": "WEB-1",
        "projectId": "100",
        "projectKey": "WEB",
        "summary": "Renew the certificate",
        "description": "It expires on Friday.\nAsk the supplier.",
        "type": "Task",
        "status": "To Do",
        "statusCategory": "todo",
        "priority": "Medium",
        "resolution": "",
        "assigneeId": "ANA",
        "assigneeName": "Ana Ruiz",
        "assigneeEmail": "ana@example.com",
        "reporterId": "BEN",
        "reporterName": "Ben Okafor",
        "labels": ["security"],
        "components": ["Hosting"],
        "fixVersions": ["2.4"],
        "parentId": "9",
        "parentKey": "WEB-9",
        "sprintIds": ["37"],
        "links": [{"relation": "is blocked by", **link}, {"relation": "blocks", **link}],
        "customFields": [
            {"id": "customfield_1", "name": "Story points", "value": "5"},
            {"id": "customfield_2", "name": "Team", "value": "Platform"},
        ],
        "dueDate": "2026-01-09",
        "url": f"https://{SITE}/browse/WEB-1",
        "createdAt": "2026-01-05T12:00:00+00:00",
        "updatedAt": "2026-01-05T12:00:00+00:00",
        "resolvedAt": None,
    }


def test_a_sync_reads_only_what_changed(account: Account, provider: Any) -> None:
    pass_time(provider, minutes=10)
    account.connect()
    pass_time(provider, minutes=20)
    provider.set_status("1", "Done")
    provider.calls.clear()
    account.sync()
    assert account.read("/issues/WEB-1")["statusCategory"] == "done"
    assert provider.searches() == [
        'project in (100,200) AND updated >= "-26m" ORDER BY created ASC',
        "id in (1) ORDER BY created ASC",
    ]


def test_a_change_that_the_search_shows_late_is_not_missed(account: Account, provider: Any) -> None:
    account.connect()
    pass_time(provider, minutes=10)
    provider.set_status("1", "Done")
    provider.unindexed.add("1")
    pass_time(provider, minutes=3)
    account.sync()
    provider.unindexed.clear()
    pass_time(provider, minutes=10)
    account.sync()
    assert account.read("/issues/WEB-1")["status"] == "Done"


def test_comments_are_added_changed_and_removed(account: Account, provider: Any) -> None:
    provider.comment("1", "91", "First")
    pass_time(provider, minutes=1)
    provider.comment("1", "92", "Second", visibility={"type": "role", "value": "Administrators"})
    account.connect()
    assert [item["restrictedTo"] for item in account.read("/comments")["items"]] == ["", "Administrators"]
    provider.comments["1"].pop(0)
    provider.comments["1"][0]["body"] = doc(paragraph("Changed"))
    pass_time(provider, minutes=1)
    provider.comment("1", "93", "Third")
    account.sync()
    assert [item["body"] for item in account.read("/comments", issue="1")["items"]] == ["Changed", "Third"]


def test_a_long_discussion_is_read_to_the_end(account: Account, provider: Any) -> None:
    provider.page_size = 3
    provider.comments_included = 2
    for number in range(8):
        provider.comment("1", f"9{number}", f"Comment {number}")
    account.connect()
    assert len(account.ids("/comments", issue="WEB-1")) == 8


@pytest.mark.parametrize("projects", ["", "WEB, OPS"])
def test_a_deleted_issue_goes_with_its_comments(account: Account, provider: Any, projects: str) -> None:
    provider.comment("1", "91", "Hello")
    account.connect(projects=projects)
    provider.delete("1")
    pass_time(provider, minutes=61)
    account.sync()
    assert account.ids("/issues") == ["2"]
    assert account.ids("/comments") == []


def test_the_check_for_deleted_issues_runs_once_an_hour(account: Account, provider: Any) -> None:
    account.connect()
    provider.calls.clear()
    for _sync in range(8):
        pass_time(provider, minutes=15)
        account.sync()
    checks = [query for path, query in provider.calls if query.get("fields") == "id" and "updated" not in query["jql"]]
    assert len(checks) == 2


def test_an_issue_that_the_search_does_not_show_yet_is_not_deleted(account: Account, provider: Any) -> None:
    account.connect()
    provider.unindexed.add("1")
    pass_time(provider, minutes=61)
    account.sync()
    assert sorted(account.ids("/issues")) == ["1", "2"]


def test_an_issue_that_the_search_still_shows_after_it_is_gone(account: Account, provider: Any) -> None:
    """One wrong id makes Jira refuse the whole question."""

    provider.ghosts.add("999")
    account.connect()
    assert account.detail()["status"] == "active"
    assert sorted(account.ids("/issues")) == ["1", "2"]


def test_an_issue_that_moves_keeps_its_id_and_comments(account: Account, provider: Any) -> None:
    provider.comment("1", "91", "Hello")
    account.connect()
    pass_time(provider, minutes=15)
    provider.move("1", "OPS-7")
    account.sync()
    issue = account.read("/issues/OPS-7")
    assert (issue["id"], issue["projectKey"], issue["url"]) == ("1", "OPS", f"https://{SITE}/browse/OPS-7")
    assert account.read("/comments", issue="OPS-7")["items"][0]["issueKey"] == "OPS-7"
    assert account.refused("/issues/WEB-1", 404)["code"] == "not_found"
    assert account.ids("/issues", project="WEB") == []


def test_an_issue_that_moves_out_of_the_chosen_projects_is_removed(account: Account, provider: Any) -> None:
    account.connect(projects="WEB")
    provider.move("1", "OPS-7")
    pass_time(provider, minutes=61)
    account.sync()
    assert account.ids("/issues") == []


def test_only_the_chosen_projects_are_read(account: Account) -> None:
    account.connect(projects="web")
    assert account.ids("/projects") == ["100"]
    assert account.ids("/issues") == ["1"]


def test_projects_can_be_added_and_left_out_on_the_form(account: Account, provider: Any) -> None:
    provider.comment("1", "91", "Hello")
    account.connect(projects="WEB")
    pass_time(provider, hours=3)
    account.sync()
    account.change_settings(projects="OPS")
    account.sync()
    assert (account.ids("/projects"), account.ids("/issues"), account.ids("/comments")) == (["200"], ["2"], [])
    assert account.ids("/sprints") == []


def test_a_project_without_sprints(account: Account, provider: Any) -> None:
    account.connect(projects="OPS")
    assert account.ids("/sprints") == []
    assert account.read("/issues/OPS-1")["sprintIds"] == []
    assert not any("/board/6/" in path for path in provider.paths()), "a kanban board is not asked"


def test_a_sprint_is_closed_and_another_deleted(account: Account, provider: Any) -> None:
    provider.add_sprint(38, "Sprint 13", "future")
    account.connect()
    provider.sprints["37"].update(state="closed", completeDate="2026-01-05T12:00:00.000Z")
    del provider.sprints["38"]
    account.sync()
    [sprint] = account.read("/sprints")["items"]
    assert (sprint["state"], sprint["completedAt"]) == ("closed", "2026-01-05T12:00:00+00:00")


def test_a_project_key_that_changes_changes_every_issue(account: Account, provider: Any) -> None:
    """Jira does not count it as a change of the issues, and the form still has the old key."""

    account.connect(projects="WEB")
    provider.projects["100"] = ("SITE", "Website")
    provider.old_keys["WEB"] = "SITE"
    provider.issues["1"]["key"] = "SITE-1"
    account.watch()
    pass_time(provider, hours=3)
    account.sync()
    issue = account.read("/issues/SITE-1")
    assert (issue["id"], issue["projectKey"]) == ("1", "SITE")
    assert account.notices() == []


def test_another_site_replaces_everything(account: Account, provider: Any) -> None:
    provider.comment("1", "91", "Hello")
    account.connect()
    account.watch()
    pass_time(provider, hours=3)
    for match in ("/site/other", "/site/other"):
        provider.answer(match, 200, {"cloudId": "cloud-uc159"})
    provider.issues["1"]["fields"]["summary"] = "Of the other site"
    provider.comments["1"].clear()
    # Jira refuses to list the boards there, which must not keep the sprints of the first site.
    for _call in range(6):
        provider.answer("/rest/agile/1.0/board", 403)
    account.change_settings(site="other.atlassian.net")
    account.sync()
    issue = account.read("/issues/1")
    assert (issue["summary"], issue["url"]) == ("Of the other site", "https://other.atlassian.net/browse/WEB-1")
    assert (account.ids("/comments"), account.ids("/sprints")) == ([], [])
    assert account.notices() == []


def test_a_renamed_custom_field_is_right_after_a_full_resync(account: Account, provider: Any) -> None:
    provider.change("1", customfield_1=3)
    account.connect()
    provider.fields[1]["name"] = "Effort"
    account.sync("full")
    assert account.read("/issues/1")["customFields"][0]["name"] == "Effort"


def test_many_issues_are_read_page_by_page(account: Account, provider: Any) -> None:
    provider.page_size = 40
    for number in range(10, 260):
        provider.add_issue(str(number), f"WEB-{number}")
    account.connect()
    assert len(account.ids("/issues")) == 252


def test_a_first_load_that_a_limit_stopped_goes_on_from_there(account: Account, provider: Any) -> None:
    real_time(provider)
    for number in range(10, 460):
        provider.add_issue(str(number), f"WEB-{number}")
    account.create()
    provider.calls_left = 12
    account.run_jobs()
    assert 0 < len(account.ids("/issues", limit=500)) < 452
    provider.calls_left = None
    provider.calls.clear()
    account.wait(2)
    assert len(account.ids("/issues", limit=500)) == 452
    assert len(provider.searches("id in")) < 5, "what was read is not read again"


def test_a_first_load_that_a_sync_finished_is_not_repeated(account: Account, provider: Any) -> None:
    real_time(provider)
    account.create()
    provider.calls_left = 6
    account.run_jobs()
    account.sync()
    provider.calls_left = 2
    account.wait(1)  # The first load is refused again, so the sync comes first.
    provider.calls_left = None
    provider.calls.clear()
    account.wait(1)
    assert [run["status"] for run in account.runs()][:2] == ["succeeded", "succeeded"]
    assert len(provider.searches("id in")) == 1


def test_a_full_resync_reads_every_issue_again(account: Account, provider: Any) -> None:
    account.connect()
    account.watch()
    provider.issues["1"]["fields"]["summary"] = "Changed without a new time"
    pass_time(provider, minutes=30)
    account.sync("full")
    assert account.read("/issues/1")["summary"] == "Changed without a new time"
    assert account.notices() == [], "a full resync tells webhooks nothing"


def test_webhooks_hear_of_a_change_once(account: Account, provider: Any) -> None:
    account.connect()
    account.watch()
    provider.set_status("1", "Done")
    account.sync()
    account.sync()
    assert account.notices() == [("record.updated", "1")]


@pytest.mark.parametrize(
    ("match", "body"),
    [
        ("/search/jql", {}),
        ("/project/search", {"values": None}),
        ("/field", {}),
        ("/myself", []),
    ],
)
def test_a_broken_answer_deletes_nothing(account: Account, provider: Any, match: str, body: Any) -> None:
    account.connect()
    pass_time(provider, minutes=61)
    provider.answer(match, 200, body)
    account.sync()
    assert account.runs()[1]["status"] == "failed"
    assert (len(account.ids("/issues")), len(account.ids("/projects")), len(account.ids("/sprints"))) == (2, 2, 1)


def test_the_sync_runs_every_15_minutes(account: Account, provider: Any) -> None:
    real_time(provider)
    account.connect()
    runs = len(account.runs())
    account.wait(14)
    assert len(account.runs()) == runs
    account.wait(2)
    assert len(account.runs()) == runs + 1


def test_a_broken_list_of_ids_deletes_nothing(account: Account, provider: Any) -> None:
    account.connect()
    pass_time(provider, minutes=61)
    provider.answer("/search/jql", 200, {"issues": []})
    provider.answer("/search/jql", 200, {})
    account.sync()
    assert account.runs()[1]["status"] == "failed"
    assert len(account.ids("/issues")) == 2


def test_a_slow_sync_misses_no_change(account: Account, provider: Any) -> None:
    """Jira counts the minutes back from the moment of the search, not from the start of the sync."""

    account.connect()
    pass_time(provider, minutes=1)
    provider.set_status("1", "Done")

    def slow(path: str) -> None:
        if path.endswith("/sprint") and not provider.searches("updated"):
            pass_time(provider, minutes=30)

    pass_time(provider, minutes=1)
    provider.calls.clear()
    provider.before_answer = slow
    account.sync()
    assert account.read("/issues/1")["status"] == "Done"


def test_a_change_during_a_sync_is_found_by_the_next_one(account: Account, provider: Any) -> None:
    pass_time(provider, minutes=10)
    account.connect()
    pass_time(provider, minutes=10)
    provider.change("1")

    def change(path: str) -> None:
        # The list of changed issues was sent already.
        if path.endswith("/search/jql") and provider.searches("id in"):
            provider.before_answer = None
            provider.set_status("2", "Done")
            pass_time(provider, minutes=30)

    provider.calls.clear()
    provider.before_answer = change
    account.sync()
    assert account.read("/issues/2")["status"] != "Done"
    account.sync()
    assert account.read("/issues/2")["status"] == "Done"


def test_a_change_during_a_full_read_is_not_missed(account: Account, provider: Any) -> None:
    provider.page_size = 1

    def change(path: str) -> None:
        # Issue 1 was sent already, and the page with issue 2 is asked for.
        if path.endswith("/search/jql") and len(provider.searches("id in")) == 2:
            provider.before_answer = None
            pass_time(provider, minutes=30)
            provider.set_status("1", "Done")
            pass_time(provider, minutes=30)

    provider.before_answer = change
    account.connect()
    assert account.read("/issues/1")["status"] == "To Do"
    account.sync()
    assert account.read("/issues/1")["status"] == "Done"


@pytest.mark.parametrize("status", [500, 403])
def test_an_issue_that_jira_cannot_answer_for_does_not_stop_the_others(
    account: Account, provider: Any, status: int
) -> None:
    provider.add_issue("3", "WEB-3")
    provider.broken["2"] = status
    account.connect()
    assert sorted(account.ids("/issues")) == ["1", "3"]
    detail = account.detail()
    assert detail["status"] == "active"
    assert "1 of the issues, such as the id 2" in detail["last_error"]
    provider.set_status("1", "Done")
    pass_time(provider, minutes=15)
    account.sync()
    assert account.read("/issues/1")["status"] == "Done"
    provider.broken.clear()
    pass_time(provider, minutes=15)
    account.sync()
    assert sorted(account.ids("/issues")) == ["1", "2", "3"]
    assert account.detail()["last_error"] is None


def test_an_outage_in_the_middle_is_a_failure(account: Account, provider: Any) -> None:
    for number in range(10, 20):
        provider.add_issue(str(number), f"WEB-{number}")
    account.connect()
    for issue_id in provider.issues:
        provider.change(issue_id)
        provider.broken[issue_id] = 503
    provider.calls.clear()
    account.sync()
    assert account.runs()[1]["status"] == "failed"
    assert len({path for path in provider.paths("/issue/")}) == 3, "it does not try them all"


def test_a_board_that_fails_does_not_stop_the_issues(account: Account, provider: Any) -> None:
    provider.boards["8"] = {"id": 8, "name": "Other", "type": "scrum", "project": "100"}
    account.connect()
    provider.sprints.clear()
    for _try in range(4):
        provider.answer("/board/5/sprint", 500)
    provider.set_status("1", "Done")
    account.sync()
    assert account.read("/issues/1")["status"] == "Done"
    assert account.ids("/sprints") == ["37"], "it may still be there"
    account.sync()
    assert account.ids("/sprints") == []


@pytest.mark.parametrize("status", [403, 500])
def test_boards_that_are_refused_for_a_moment_delete_no_sprint(account: Account, provider: Any, status: int) -> None:
    account.connect()
    for _try in range(4 if status == 500 else 1):
        provider.answer("/rest/agile/1.0/board", status)
    account.sync()
    assert account.ids("/sprints") == ["37"]


def test_a_large_site_reads_its_sprints_once_an_hour(account: Account, provider: Any) -> None:
    for number in range(100, 200):
        provider.boards[str(number)] = {"id": number, "name": "Board", "type": "simple", "project": "100"}
    account.connect()
    provider.calls.clear()
    pass_time(provider, minutes=15)
    account.sync()
    assert provider.paths("/sprint") == []
    pass_time(provider, minutes=50)
    account.sync()
    assert len(provider.paths("/sprint")) == 102


def test_a_project_that_cannot_be_searched_does_not_stop_the_others(account: Account, provider: Any) -> None:
    provider.broken["200"] = 400
    account.connect()
    assert account.ids("/issues") == ["1"]
    assert account.detail()["status"] == "active"


def test_projects_that_can_not_be_searched_at_all_delete_nothing(account: Account, provider: Any) -> None:
    account.connect()
    provider.broken.update({"100": 400, "200": 400})
    pass_time(provider, minutes=61)
    account.sync()
    assert "does not let this account search" in str(account.runs()[1])
    assert len(account.ids("/issues")) == 2


def test_an_account_that_lost_every_project_deletes_nothing(account: Account, provider: Any) -> None:
    account.connect()
    provider.projects.clear()
    account.sync()
    assert "none of the projects" in str(account.runs()[1])
    assert len(account.ids("/issues")) == 2


def test_a_deleted_project_goes_with_its_issues_and_is_named(account: Account, provider: Any) -> None:
    account.connect(projects="WEB, OPS")
    del provider.issues["2"], provider.projects["200"]
    pass_time(provider, minutes=5)
    account.sync()
    assert (account.ids("/projects"), account.ids("/issues")) == (["100"], ["1"])
    assert "no project with the key OPS" in account.detail()["last_error"]


def test_a_project_that_slips_off_the_list_is_kept(account: Account, provider: Any) -> None:
    account.connect()
    account.watch()
    provider.answer("/project/search", 200, {"values": [provider._project("100")], "isLast": True})
    account.sync()
    assert len(account.ids("/issues")) == 2
    assert account.notices() == []


def test_archived_issues_and_projects_are_removed(account: Account, provider: Any) -> None:
    account.connect()
    provider.unindexed.add("1")
    provider.issues["1"]["fields"]["softArchived"] = True
    pass_time(provider, minutes=61)
    account.sync()
    assert account.ids("/issues") == ["2"]
    archived = {**provider._project("200"), "archived": True}
    provider.answer("/project/search", 200, {"values": [provider._project("100"), archived], "isLast": True})
    provider.answer("/project/200", 200, archived)
    account.sync()
    assert account.ids("/issues") == []


def test_an_issue_without_dates_is_stored(account: Account, provider: Any) -> None:
    provider.issues["1"]["fields"]["created"] = None
    provider.comment("1", "91", "Hello", created=None, updated=None)
    provider.issues["1"]["fields"]["resolutiondate"] = "soon"
    account.connect()
    assert account.read("/issues/1")["createdAt"] is None
    assert account.read("/comments/91")["updatedAt"] is None


def test_a_full_resync_after_a_read_that_stopped_long_ago_starts_again(account: Account, provider: Any) -> None:
    real_time(provider)
    for number in range(10, 260):
        provider.add_issue(str(number), f"WEB-{number}")
    account.connect()

    def stop(path: str) -> None:
        # The first 100 issues are stored, and the next ones are asked for.
        if len(set(provider.searches("id in"))) == 2:
            provider.calls_left = 0

    provider.calls.clear()
    provider.before_answer = stop
    account.sync("full")
    assert provider.calls_left == 0, "the read was stopped halfway"
    provider.before_answer = provider.calls_left = None
    provider.issues["1"]["fields"]["summary"] = "Changed without a new time"
    pass_time(provider, minutes=20)
    account.wait(2)
    assert account.read("/issues/1")["summary"] == "Changed without a new time"


def test_a_sync_waits_as_long_as_jira_asks(account: Account, provider: Any) -> None:
    real_time(provider)
    account.connect()
    provider.answer("/myself", 429, headers={"Retry-After": "300"})
    account.sync()
    provider.calls.clear()
    account.wait(4)
    assert provider.calls == []
    account.wait(2)
    assert provider.calls != []
