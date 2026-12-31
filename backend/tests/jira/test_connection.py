from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from fakes.jira import CLOUD, SCOPES, SITE

from jira.helpers import TOKEN, Account, pass_time, real_time


def test_saving_the_form_connects_and_names_the_account(account: Account) -> None:
    created = account.create()
    assert (created["status"], created["last_test"]["email"]) == ("active", "ana@example.com")


@pytest.mark.parametrize("site", [f"https://{SITE}", f" {SITE.upper()} ", f"https://{SITE}/jira/software/projects/WEB"])
def test_a_site_address_copied_from_the_browser_works(account: Account, site: str) -> None:
    assert account.create(site=site)["status"] == "active"


@pytest.mark.parametrize(
    "site",
    [
        "jira.example.com",
        "http://example.atlassian.net",
        "example.atlassian.net.evil.example",
        "evil.example/example.atlassian.net",
        "https://ana:pw@example.atlassian.net",
        "example.atlassian.net@evil.example",
        "example.atlassian.net:8443",
        "evil.example?.atlassian.net",
        "a.b.atlassian.net",
        ".atlassian.net",
    ],
)
def test_only_atlassian_cloud_is_called(account: Account, provider: Any, site: str) -> None:
    real_time(provider)
    account.create(site=site)
    assert account.problem()["field"] == "site"
    account.run_jobs()
    assert provider.calls == []


def test_a_site_that_does_not_exist(account: Account, provider: Any) -> None:
    account.create(site="nobody.atlassian.net")
    problem = account.problem()
    assert problem["field"] == "site"
    assert "nobody.atlassian.net" in problem["message"]
    assert provider.paths("/ex/jira") == []


def test_the_token_goes_only_to_the_api(account: Account, provider: Any) -> None:
    account.connect()
    for path, logins in provider.logins.items():
        assert (logins == {provider.login}) == path.startswith(f"/ex/jira/{CLOUD}/"), path
        assert logins <= {provider.login, ""}


def test_the_token_is_not_shown(account: Account) -> None:
    account.connect()
    assert TOKEN not in str(account.detail())


def test_a_wrong_token_is_an_error_on_that_field(account: Account) -> None:
    account.create(api_token="wrong")
    problem = account.problem()
    assert problem["field"] == "api_token"
    assert "does not accept" in problem["message"]


@pytest.mark.parametrize("scope", sorted(SCOPES))
def test_a_missing_scope_is_named(account: Account, provider: Any, scope: str) -> None:
    provider.scopes.discard(scope)
    account.create()
    problem = account.problem()
    assert problem["field"] == "api_token"
    assert scope in problem["message"]


def test_an_unknown_project_is_an_error_on_that_field(account: Account) -> None:
    account.create(projects="web, NOPE\nBAD-KEY")
    problem = account.problem()
    assert problem["field"] == "projects"
    assert "NOPE, BAD-KEY" in problem["message"]


def test_an_account_that_sees_no_project(account: Account, provider: Any) -> None:
    provider.projects.clear()
    provider.issues.clear()
    account.create()
    assert "sees no project" in account.problem()["message"]


def test_a_provider_that_is_down_is_not_blamed_on_the_token(account: Account, provider: Any) -> None:
    for _try in range(4):
        provider.answer("/myself", 503)
    account.create()
    assert account.problem()["field"] == ""


def test_the_token_can_be_corrected_much_later(account: Account, provider: Any) -> None:
    real_time(provider)
    account.create(api_token="wrong")
    for _wait in range(8):
        account.wait(9)
    account.change_settings(api_token=TOKEN)
    account.wait(6)
    assert account.detail()["status"] == "active"
    assert sorted(account.ids("/issues")) == ["1", "2"]


def test_an_outage_during_the_first_load_heals_by_itself(account: Account, provider: Any) -> None:
    real_time(provider)
    account.create()
    for _try in range(40):
        provider.answer("/myself", 503)
    for _wait in range(8):
        account.wait(9)
    assert account.detail()["last_error"] == "Jira did not answer.", "a long wait can be seen"
    provider.answers.clear()
    account.wait(6)
    account.wait(16)
    detail = account.detail()
    assert (detail["status"], detail["last_error"]) == ("active", None)
    assert len(account.ids("/issues")) == 2


@pytest.mark.parametrize("was_down", [False, True])
def test_a_revoked_token_is_shown_and_can_be_replaced(account: Account, provider: Any, was_down: bool) -> None:
    real_time(provider)
    for _try in range(4 if was_down else 0):
        provider.answer("/myself", 503)
    account.create()
    account.run_jobs()
    assert account.detail()["status"] == "active"
    provider.login = "ana@example.com:another"
    for _wait in range(6):
        account.wait(16)
    detail = account.detail()
    assert detail["status"] == "error"
    assert "does not accept" in detail["last_error"]
    assert len(account.ids("/issues")) == 2, "nothing is deleted"
    account.change_settings(api_token="another")
    account.wait(16)
    assert account.detail()["status"] == "active"


def test_a_wrong_project_key_stays_an_error(account: Account, provider: Any) -> None:
    real_time(provider)
    account.create(projects="WEBB")
    account.run_jobs()
    account.wait(6)
    assert account.detail()["status"] == "error"
    account.change_settings(projects="WEB")
    account.wait(6)
    assert account.detail()["status"] == "active"
    assert account.ids("/issues") == ["1"]


def test_saving_the_form_is_quick_on_a_large_site(account: Account, provider: Any) -> None:
    for number in range(300, 700):
        provider.projects[str(number)] = (f"P{number}", "Another")
        provider.boards[str(number)] = {"id": number, "name": "Board", "type": "scrum", "project": str(number)}
    account.create()
    assert len(provider.calls) <= 6


def test_a_site_without_jira_software_has_no_sprints(account: Account, provider: Any) -> None:
    provider.answer("/rest/agile/1.0/board", 403)
    provider.answer("/rest/agile/1.0/board", 403)
    provider.answer("/rest/agile/1.0/board", 403)
    account.connect()
    assert account.ids("/sprints") == []
    assert len(account.ids("/issues")) == 2


def test_the_connector_can_only_read(account: Account, provider: Any) -> None:
    account.connect()
    pass_time(provider, hours=2)
    account.sync()
    account.read("/issues/WEB-1", live=True)
    assert provider.methods == {"GET"}
    from app.connectors import jira

    used = set()
    for path in Path(str(jira.__file__)).parent.glob("*.py"):
        for item in ast.walk(ast.parse(path.read_text())):
            if isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name) and item.value.id == "httpx":
                used.add(item.attr)
    assert used == {"get", "Response", "HTTPError"}
