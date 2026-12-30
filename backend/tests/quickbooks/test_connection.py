from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from quickbooks.helpers import COMPANY, SETTINGS, Account, later, set_now, use_the_real_clock

SCOPE = "com.intuit.quickbooks.accounting"
PACKAGE = Path(__file__).resolve().parents[2] / "app" / "connectors" / "quickbooks"


def test_sign_in_asks_for_the_accounting_permission(account: Account, intuit: Any) -> None:
    created = account.create()
    assert created["status"] == "connecting"
    account.sign_in()
    [query] = intuit.authorize_queries
    assert query["scope"] == SCOPE
    assert query["response_type"] == "code"
    assert "code_challenge" not in query


def test_connect_stores_the_company(account: Account) -> None:
    account.connect()
    detail = account.detail()
    assert detail["status"] == "active"
    assert detail["last_test"] == {"ok": True}
    assert account.read("/company") == {
        "id": COMPANY,
        "environment": "production",
        "name": "Larry's Bakery",
        "country": "US",
    }


@pytest.mark.parametrize("written", ["4620 8163 6501 2345 678", " 4620816365012345678 ", "4620-8163-6501-2345-678"])
def test_the_company_id_may_have_spaces(account: Account, written: str) -> None:
    account.connect(company_id=written)
    assert account.read("/company")["id"] == COMPANY


def test_a_sandbox_company_uses_the_sandbox_address(account: Account, intuit: Any) -> None:
    intuit.environment = "sandbox"
    account.connect(environment="sandbox")
    assert {call.split("/")[1] for call in intuit.api_calls()} == {"sandbox"}
    assert account.read("/company")["environment"] == "sandbox"


@pytest.mark.parametrize("wrong", [{"company_id": "9999999999999999"}, {"environment": "sandbox"}])
def test_a_wrong_company_is_an_error_on_that_field(account: Account, intuit: Any, wrong: dict[str, str]) -> None:
    use_the_real_clock(intuit)
    account.create(**wrong)
    assert "Could not connect" in account.sign_in()
    detail = account.detail()
    assert detail["status"] == "error"
    [problem] = detail["last_test"]["problems"]
    assert problem["field"] == "company_id"
    assert problem["message"].startswith("QuickBooks refused access to company")
    assert "Copy the Company ID" in problem["hint"]
    account.run_jobs()
    assert account.refused("/company", 409)["code"] == "integration_not_ready"


def test_the_company_id_can_be_corrected(account: Account) -> None:
    account.create(company_id="9999999999999999")
    account.sign_in()
    changed = account.change_settings(company_id=COMPANY)
    assert changed["status"] == "active", changed
    account.run_jobs()
    assert account.numbers() == ["1037"]


def test_the_company_id_can_be_corrected_much_later(account: Account, intuit: Any) -> None:
    """The first load waits for the right company, however often it was tried before."""

    use_the_real_clock(intuit)
    account.create(company_id="9999999999999999")
    account.sign_in()
    for _wait in range(9):
        account.wait(9)
    assert "No QuickBooks company is connected yet" in str([run["error"] for run in account.runs()])
    assert account.detail()["last_error"] == "QuickBooks refused access to company 9999999999999999."
    account.change_settings(company_id=COMPANY)
    account.wait(5)
    assert account.numbers() == ["1037"]
    account.wait(20)
    detail = account.detail()
    assert (detail["status"], detail["last_error"]) == ("active", None)


def test_another_company_is_refused(account: Account, intuit: Any) -> None:
    """The records of two companies must not be mixed in one integration."""

    account.connect()
    intuit.company = "1111111111111111"
    account.change_settings(company_id="1111111111111111")
    [problem] = account.detail()["last_test"]["problems"]
    assert problem["field"] == "company_id"
    assert f"holds company {COMPANY} (production), not 1111111111111111 (production)" in problem["message"]
    assert account.read("/company")["id"] == COMPANY
    assert account.refused("/invoices/130", 400, live=True)["code"] == "invalid_request"


def test_the_sandbox_is_another_company_even_with_the_same_id(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.environment = "sandbox"
    account.change_settings(environment="sandbox")
    [problem] = account.detail()["last_test"]["problems"]
    assert problem["field"] == "company_id"
    assert "(sandbox)" in problem["message"]


def test_a_provider_that_is_down_is_not_blamed_on_the_company(account: Account, intuit: Any) -> None:
    account.create()
    intuit.answer("/companyinfo/", 503, {}, times=4)
    assert "Could not connect" in account.sign_in()
    [problem] = account.detail()["last_test"]["problems"]
    assert problem["field"] == "client_id"
    assert problem["message"] == "QuickBooks did not answer."


def test_a_wrong_client_secret_is_not_blamed_on_the_company(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.expire_access_tokens()
    intuit.refuse_client = True
    account.change_settings(client_secret="a-new-secret")
    [problem] = account.detail()["last_test"]["problems"]
    assert problem["field"] == "client_id"


def test_an_ended_subscription_keeps_its_own_hint(account: Account, intuit: Any) -> None:
    account.create()
    intuit.fault("/companyinfo/", 403, "6190")
    account.sign_in()
    [problem] = account.detail()["last_test"]["problems"]
    assert "check the subscription" in problem["hint"]


def test_a_refused_revoke_is_reported(account: Account, intuit: Any) -> None:
    """The core then tries again, and names the step in its log."""

    from uuid import UUID

    from app.connectors.quickbooks import on_delete
    from app.kit import runtime

    account.connect()
    intuit.revoke_status = 500
    with runtime.bind(UUID(account.id)), pytest.raises(RuntimeError, match="Intuit refused to revoke"):
        on_delete()


@pytest.mark.parametrize("bad", [{"company_id": "abc"}, {"company_id": ""}, {"environment": "moon"}])
def test_the_form_refuses_bad_values(account: Account, bad: dict[str, str]) -> None:
    response = account.submit(**bad)
    assert response.status_code == 422, response.text


def test_a_replaced_refresh_token_is_saved_and_the_old_one_not_used_again(account: Account, intuit: Any) -> None:
    account.connect()
    first = intuit.refresh_token
    intuit.expire_access_tokens()
    account.read("/invoices/130", live=True)
    second = intuit.refresh_token
    intuit.expire_access_tokens()
    account.read("/invoices/130", live=True)
    assert first != second
    assert intuit.refresh_tokens_sent == [first, second]


def test_an_ended_grant_disconnects(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.expire_access_tokens()
    intuit.grant_ended = True
    error = account.refused("/invoices/130", 409, live=True)
    assert error["code"] == "integration_disconnected"
    assert account.detail()["status"] == "disconnected"
    assert error["hint"]


def test_a_company_that_refuses_a_good_grant_is_a_missing_permission(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.answer("/invoice/130", 401, {}, times=2)
    error = account.refused("/invoices/130", 403, live=True)
    assert error["code"] == "provider_scope_missing"
    assert error["details"]["missing_scope"] == SCOPE
    assert account.detail()["status"] == "active"


def test_deleting_the_integration_ends_the_access_at_intuit(account: Account, intuit: Any) -> None:
    account.connect()
    deleted = account.api.anonymous.delete(f"/api/integrations/{account.id}", headers=account.headers)
    assert deleted.status_code < 300, deleted.text
    account.run_jobs()
    assert [set(body) for body in intuit.revoked] == [{"token"}]
    assert intuit.client == (SETTINGS["client_id"], SETTINGS["client_secret"])


def test_deleting_works_when_the_access_already_ended(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.expire_access_tokens()
    intuit.grant_ended = True
    account.refused("/invoices/130", 409, live=True)
    deleted = account.api.anonymous.delete(f"/api/integrations/{account.id}", headers=account.headers)
    assert deleted.status_code < 300, deleted.text
    account.run_jobs()
    assert intuit.revoke_calls == 0
    gone = account.api.anonymous.get(f"/api/integrations/{account.id}", headers=account.headers)
    assert gone.status_code == 404


def test_the_client_can_only_send_get(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every public call of the client, with every way httpx can send something else closed."""

    import httpx

    from app.connectors.quickbooks import client as module
    from app.connectors.quickbooks.entities import ENTITIES
    from app.kit import oauth
    from app.kit.errors import ApiError

    sent: list[str] = []

    def get(url: str, **kwargs: Any) -> httpx.Response:
        assert set(kwargs) == {"headers", "params", "timeout"}
        sent.append(url)
        raise httpx.ConnectError("no network in this test")

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the client must only send GET")

    for name in ("post", "put", "patch", "delete", "request", "stream", "Client", "AsyncClient"):
        monkeypatch.setattr(httpx, name, refuse)
    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(oauth, "access_token", lambda: "token")
    monkeypatch.setattr(module, "_sleep", lambda _seconds: None)
    client = module.QuickBooksClient(dict(SETTINGS))
    calls: dict[str, Callable[[], Any]] = {
        "company_info": lambda: client.company_info(),
        "list_page": lambda: client.list_page(ENTITIES[0], start=1),
        "find": lambda: client.find(ENTITIES[0], ["1"]),
        "changes": lambda: client.changes(ENTITIES, since=later()),
        "read_one": lambda: client.read_one(ENTITIES[0], "1"),
    }
    public = {name for name in dir(client) if not name.startswith("_")}
    assert public == set(calls), "add the new call here"
    for call in calls.values():
        with pytest.raises(ApiError):
            call()
    assert len(sent) == len(calls) * (module.RETRIES + 1)


def test_the_package_sends_nothing_else() -> None:
    """The one POST in the package ends the access at Intuit. It does not go to the accounting API."""

    found: dict[str, set[str]] = {}
    for path in sorted(PACKAGE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "httpx":
                found.setdefault(path.name, set()).add(node.attr)
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in node.names] + [getattr(node, "module", None) or ""]
                assert not {"requests", "urllib.request", "http.client", "socket"} & set(names), path.name
    assert found == {
        "client.py": {"get", "HTTPError", "Response"},
        "disconnect.py": {"post"},
        "errors.py": {"Response"},
    }
    source = (PACKAGE / "disconnect.py").read_text(encoding="utf-8")
    assert "REVOKE_URL,\n" in source and "API_BASES" not in source


def test_a_whole_life_sends_only_get_to_quickbooks(account: Account, intuit: Any) -> None:
    account.connect()
    set_now(intuit, later(days=2))
    account.sync()
    account.sync("full")
    account.read("/invoices/130", live=True)
    account.api.anonymous.delete(f"/api/integrations/{account.id}", headers=account.headers)
    account.run_jobs()
    assert set(intuit.methods) == {"GET"}
