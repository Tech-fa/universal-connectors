from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from quickbooks.helpers import NOW, Account, invoice, later, set_now, use_the_real_clock


@pytest.fixture
def small_pages(monkeypatch: pytest.MonkeyPatch) -> int:
    from app.connectors.quickbooks import client, sync

    monkeypatch.setattr(client, "PAGE", 3)
    monkeypatch.setattr(sync, "PAGE", 3)
    return 3


def many(intuit: Any, count: int, *, first: int = 200) -> set[str]:
    ids = {str(first + index) for index in range(count)}
    for record_id in ids:
        intuit.put("Invoice", record_id, **invoice(f"n{record_id}"))
    return ids


def test_the_first_load_reads_every_kind(account: Account, intuit: Any) -> None:
    for entity in ("Payment", "Bill", "Vendor", "Item", "Account"):
        intuit.put(entity, "7")
    account.connect()
    assert account.detail()["status"] == "active"
    for path in ("payments", "bills", "vendors", "items", "accounts"):
        assert account.ids(f"/{path}") == {"7"}, path
    assert account.ids("/customers") == {"1"}
    assert account.numbers() == ["1037"]


def test_a_quiet_sync_is_one_call(account: Account, intuit: Any) -> None:
    account.connect()
    set_now(intuit, later(minutes=20))
    intuit.calls.clear()
    run = account.sync()
    assert run["status"] == "succeeded"
    assert (run["records_added"], run["records_updated"], run["records_deleted"]) == (0, 0, 0)
    [call] = intuit.api_calls()
    assert "/cdc" in call


def test_changes_are_fetched(account: Account, intuit: Any) -> None:
    account.connect()
    set_now(intuit, later(minutes=20))
    intuit.put("Invoice", "130", Balance=0, LinkedTxn=[{"TxnId": "163", "TxnType": "Payment"}])
    intuit.put("Invoice", "131", **invoice("new"))
    intuit.put("Payment", "163", TotalAmt=100.0)
    run = account.sync()
    assert (run["records_added"], run["records_updated"], run["records_deleted"]) == (2, 1, 0)
    assert account.read("/invoices/130")["status"] == "paid"
    assert account.ids("/payments") == {"163"}


def test_a_deleted_invoice_is_removed(account: Account, intuit: Any) -> None:
    """An id is only unique within one kind, so the payment with the same id stays."""

    intuit.put("Payment", "130", TotalAmt=5.0)
    account.connect()
    set_now(intuit, later(minutes=20))
    intuit.delete("Invoice", "130")
    assert account.sync()["records_deleted"] == 1
    assert account.ids("/invoices") == set()
    assert account.ids("/payments") == {"130"}


def test_a_voided_invoice_stays_and_is_marked(account: Account, intuit: Any) -> None:
    account.connect()
    set_now(intuit, later(minutes=20))
    intuit.put("Invoice", "130", TotalAmt=0, Balance=0, PrivateNote="Voided")
    account.sync()
    assert account.read("/invoices/130")["status"] == "voided"
    assert account.numbers(status="open") == []


def test_a_customer_made_inactive_stays(account: Account, intuit: Any) -> None:
    account.connect()
    set_now(intuit, later(minutes=20))
    intuit.put("Customer", "1", Active=False)
    account.sync()
    assert account.read("/customers/1")["active"] is False


def test_a_change_saved_late_is_not_missed(account: Account, intuit: Any) -> None:
    """A change can carry a time from just before the last sync, because it was still being saved."""

    account.connect()
    set_now(intuit, later(minutes=20))
    account.sync()
    intuit.now = later(minutes=18)
    intuit.put("Invoice", "131", **invoice("slow"))
    set_now(intuit, later(minutes=40))
    account.sync()
    assert "slow" in account.numbers()


def test_kinds_that_were_read_at_different_times(account: Account, intuit: Any) -> None:
    """A run that failed halfway leaves some kinds further than others."""

    from uuid import UUID

    from app.jobs.connector_jobs import save_position

    account.connect()
    intuit.now = later(minutes=10)
    intuit.put("Invoice", "131", **invoice("new"))
    ahead = {"since": later(minutes=30).isoformat(), "fullReadAt": later(minutes=30).isoformat()}
    save_position(UUID(account.id), "quickbooks.customer", ahead)
    set_now(intuit, later(minutes=40))
    account.sync()
    assert "new" in account.numbers()


def test_the_time_of_quickbooks_counts_from_the_first_load(account: Account, intuit: Any) -> None:
    from app.kit import runtime

    runtime.set_clock(lambda: later(hours=1))
    account.connect()
    intuit.now = later(minutes=20)
    intuit.put("Invoice", "131", **invoice("new"))
    account.sync()
    assert "new" in account.numbers()


def test_the_time_of_quickbooks_counts(account: Account, intuit: Any) -> None:
    """A clock here that runs an hour ahead must not hide a change."""

    from app.kit import runtime

    account.connect()
    runtime.set_clock(lambda: later(minutes=80))
    intuit.now = later(minutes=20)
    account.sync()
    intuit.now = later(minutes=30)
    intuit.put("Invoice", "131", **invoice("new"))
    intuit.now = later(minutes=40)
    account.sync()
    assert "new" in account.numbers()


def test_balances_are_read_again_once_a_day(account: Account, intuit: Any) -> None:
    account.connect()
    set_now(intuit, later(minutes=20))
    account.sync()
    intuit.put_quietly("Customer", "1", Balance=42.0)
    set_now(intuit, later(hours=23))
    account.sync()
    assert account.read("/customers/1")["balance"] == 100.0
    set_now(intuit, later(hours=24))
    intuit.calls.clear()
    account.sync()
    assert account.read("/customers/1")["balance"] == 42.0
    assert intuit.api_calls("FROM Invoice") == [], "transactions are not read again"
    set_now(intuit, later(hours=25))
    intuit.calls.clear()
    account.sync()
    assert len(intuit.api_calls()) == 1


def test_a_long_pause_ends_in_a_full_read(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.delete("Invoice", "130")
    intuit.put("Invoice", "131", **invoice("new"))
    set_now(intuit, later(days=40))
    intuit.calls.clear()
    run = account.sync()
    assert run["status"] == "succeeded", run
    assert account.numbers() == ["new"]
    assert intuit.api_calls("/cdc") == []


def test_more_changes_than_fit_in_one_answer(account: Account, intuit: Any) -> None:
    """QuickBooks leaves the rest out without a word. Each kind is then asked for on its own."""

    account.connect()
    set_now(intuit, later(minutes=20))
    invoices = many(intuit, 600)
    for number in range(600):
        intuit.put("Payment", str(number + 5000), TotalAmt=1.0)
    intuit.calls.clear()
    account.sync()
    assert intuit.api_calls("SELECT") == []
    assert len(intuit.api_calls("/cdc")) == 8
    assert _count(account, "/invoices") == len(invoices) + 1
    assert _count(account, "/payments") == 600


def test_more_changes_of_one_kind_than_fit(account: Account, intuit: Any) -> None:
    account.connect()
    set_now(intuit, later(minutes=20))
    many(intuit, 1100)
    intuit.delete("Invoice", "130")
    intuit.put("Customer", "2", DisplayName="New")
    run = account.sync()
    assert run["status"] == "succeeded", run
    assert _count(account, "/invoices") == 1100
    assert account.call("/invoices/130").status_code == 404
    assert account.ids("/customers") == {"1", "2"}


def assert_not_finished(account: Account) -> None:
    """The run failed, and the core will try it again."""

    assert "QuickBooks did not answer." in [run["error"] for run in account.runs()]


def _count(account: Account, path: str) -> int:
    seen: set[str] = set()
    cursor: dict[str, str] = {}
    while True:
        page = account.read(path, limit=500, **cursor)
        seen |= {item["id"] for item in page["items"]}
        if not page["next_cursor"]:
            return len(seen)
        cursor = {"cursor": page["next_cursor"]}


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5, 6, 7])
def test_every_page_is_read(account: Account, intuit: Any, small_pages: int, count: int) -> None:
    intuit.delete("Invoice", "130")
    ids = many(intuit, count)
    account.connect()
    assert account.ids("/invoices") == ids


def test_a_record_deleted_between_two_pages_hides_no_other(
    account: Account, intuit: Any, small_pages: int
) -> None:
    ids = many(intuit, 7) | {"130"}
    pages: list[str] = []

    def delete_after_the_first_page(_path: str, query: dict[str, str]) -> None:
        if "FROM Invoice" in query.get("query", ""):
            pages.append(query["query"])
            if len(pages) == 2:
                intuit.delete("Invoice", "200")

    intuit.before_answer = delete_after_the_first_page
    account.connect()
    assert account.ids("/invoices") == ids - {"200"}


def test_a_list_that_keeps_moving_fails_without_losing_records(
    account: Account, intuit: Any, small_pages: int
) -> None:
    ids = many(intuit, 5) | {"130"}
    account.connect()
    intuit.before_answer = lambda _path, query: "FROM Invoice" in query.get("query", "") and intuit.put(
        "Invoice", str(100 - len(intuit.records["Invoice"])), **invoice("moving")
    )
    account.sync("full")
    assert_not_finished(account)
    assert ids <= account.ids("/invoices")


def test_a_full_resync_removes_what_is_gone(account: Account, intuit: Any) -> None:
    many(intuit, 3)
    intuit.put("Vendor", "46", DisplayName="Gone")
    account.connect()
    del intuit.records["Invoice"]["200"]
    del intuit.records["Vendor"]["46"]
    assert account.sync("full")["status"] == "succeeded"
    assert account.ids("/invoices") == {"130", "201", "202"}
    assert account.ids("/vendors") == set()


def test_a_record_missing_from_the_pages_is_checked_before_it_is_removed(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.answer("SELECT * FROM Invoice ORDERBY", 200, {"QueryResponse": {}, "time": NOW.isoformat()})
    account.sync("full")
    assert account.numbers() == ["1037"]


@pytest.mark.parametrize("body", [{}, {"time": NOW.isoformat()}, b"<html>", []])
def test_a_broken_answer_deletes_nothing(account: Account, intuit: Any, body: Any) -> None:
    account.connect()
    intuit.answer("SELECT * FROM Invoice", 200, body, times=8)
    account.sync("full")
    assert_not_finished(account)
    assert account.numbers() == ["1037"]


def test_a_fault_inside_the_changes_is_not_an_empty_answer(account: Account, intuit: Any) -> None:
    account.connect()
    set_now(intuit, later(minutes=20))
    intuit.put("Invoice", "131", **invoice("new"))
    fault = {"Fault": {"Error": [{"Message": "x", "code": "10000"}], "type": "SystemFault"}}
    intuit.answer("/cdc", 200, {"CDCResponse": [{"QueryResponse": [fault]}], "time": later(minutes=20).isoformat()})
    account.sync()
    assert "new" in account.numbers()


def test_a_limit_pauses_the_sync_and_then_it_goes_on(account: Account, intuit: Any, waits: list[float]) -> None:
    account.connect()
    use_the_real_clock(intuit)
    account.sync()
    intuit.put("Invoice", "131", **invoice("new"))
    intuit.answer("/cdc", 429, {}, {"Retry-After": "45"})
    account.sync()
    assert waits == []
    assert "QuickBooks rate-limited the sync." in [run["error"] for run in account.runs()]
    with psycopg.connect(account.api.database_url) as connection:
        row = connection.execute("SELECT jobs_paused_until - now() FROM integrations").fetchone()
    assert row is not None and timedelta(seconds=30) < row[0] <= timedelta(seconds=45)
    assert "new" not in account.numbers()
    assert account.detail()["status"] == "active"

    account.wait(1)
    assert "new" in account.numbers()


def test_an_ended_grant_stops_the_sync(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.expire_access_tokens()
    intuit.grant_ended = True
    account.sync()
    assert account.detail()["status"] == "disconnected"
    intuit.calls.clear()
    account.wait(30)
    assert intuit.api_calls() == []


def test_the_sync_is_scheduled(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.put("Invoice", "131", **invoice("new"))
    account.run_jobs()
    assert "new" not in account.numbers()
    account.wait(30)
    assert "new" in account.numbers()


def test_webhooks_hear_of_changes_but_not_of_a_full_read(account: Account, intuit: Any) -> None:
    account.connect()
    account.watch("quickbooks.invoice", "quickbooks.customer")
    set_now(intuit, later(minutes=20))
    intuit.put("Invoice", "131", **invoice("new"))
    account.sync()
    assert account.events() == [("record.added", "131")]

    intuit.put_quietly("Customer", "1", Balance=200.0)
    set_now(intuit, later(days=2))
    account.sync()
    assert account.events()[1:] == [("record.updated", "1")], "the daily read tells about a balance that moved"

    intuit.put("Invoice", "132", **invoice("newer"))
    set_now(intuit, later(days=60))
    account.sync()
    assert "newer" in account.numbers()
    assert len(account.events()) == 2


def test_a_character_the_database_refuses_does_not_stop_the_sync(account: Account, intuit: Any) -> None:
    intuit.put("Customer", "2", DisplayName="Bad\x00Name")
    account.connect()
    assert account.read("/customers/2")["name"] == "BadName"


def test_a_changed_company_is_not_synced(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.company = "1111111111111111"
    account.change_settings(company_id="1111111111111111")
    intuit.calls.clear()
    account.wait(30)
    assert "holds company" in str([run["error"] for run in account.runs()])
    assert intuit.api_calls("query") == [] and intuit.api_calls("/cdc") == []
