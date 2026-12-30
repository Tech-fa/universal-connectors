from __future__ import annotations

from typing import Any

import pytest

from quickbooks.helpers import Account, invoice, later, ref, set_now

DINER = ("1", "Red Rock Diner")
SHOP = ("2", "Bill's Windsurf Shop")


@pytest.fixture
def books(account: Account, intuit: Any) -> Account:
    """Five invoices on 5 January: open, overdue, partly paid and overdue, paid, and voided."""

    intuit.put("Customer", "2", DisplayName="Bill's Windsurf Shop", Balance=30.5)
    intuit.put("Invoice", "131", **invoice("late", TxnDate="2025-11-01", DueDate="2025-12-01", Balance=100.0))
    intuit.put(
        "Invoice",
        "132",
        **invoice("partly", customer=SHOP, TxnDate="2025-12-01", DueDate="2026-01-04", TotalAmt=90.0, Balance=30.5),
    )
    intuit.put("Invoice", "133", **invoice("paid", customer=SHOP, DueDate="2025-12-02", Balance=0))
    intuit.put(
        "Invoice",
        "134",
        **invoice("voided", DueDate="2025-12-03", TotalAmt=0, Balance=0, PrivateNote="Voided - sent twice"),
    )
    return account.connect()


def test_overdue_invoices_name_the_customer_and_the_balance(books: Account) -> None:
    found = books.items("/invoices", status="overdue", sort="dueDate")
    assert [(item["number"], item["customerName"], item["balance"], item["currency"]) for item in found] == [
        ("late", "Red Rock Diner", 100.0, "USD"),
        ("partly", "Bill's Windsurf Shop", 30.5, "USD"),
    ]


def test_unpaid_invoices(books: Account) -> None:
    assert books.numbers(status="open", sort="dueDate") == ["late", "partly", "1037"]


def test_an_invoice_due_today_is_not_overdue(books: Account, intuit: Any) -> None:
    set_now(intuit, later(days=27))  # 1 February, the day invoice 1037 is due
    assert "1037" not in books.numbers(status="overdue")
    set_now(intuit, later(days=28))
    assert "1037" in books.numbers(status="overdue")


@pytest.mark.parametrize(
    ("sent", "numbers"),
    [
        ({"status": "paid"}, {"paid"}),
        ({"status": "voided"}, {"voided"}),
        ({"customer": "2"}, {"partly", "paid"}),
        ({"customer": "Bill's Windsurf Shop"}, {"partly", "paid"}),
        ({"customer": "2", "status": "overdue"}, {"partly"}),
        ({"due_from": "2025-12-02", "due_to": "2026-01-04"}, {"partly", "paid", "voided"}),
        ({"due_to": "2025-12-01"}, {"late"}),
        ({"date_from": "2025-12-01", "date_to": "2025-12-31"}, {"partly"}),
        ({"min_balance": 30.5}, {"1037", "late", "partly"}),
        ({"min_balance": 30.51}, {"1037", "late"}),
        ({"max_balance": 0}, {"paid", "voided"}),
        ({"q": "windsurf"}, {"partly", "paid"}),
        ({"q": "late"}, {"late"}),
        ({"updated_since": "2026-01-05T07:00:00-05:00"}, {"1037", "late", "partly", "paid", "voided"}),
        ({"updated_since": "2026-01-05T07:00:01-05:00"}, set()),
    ],
)
def test_invoice_filters(books: Account, sent: dict[str, Any], numbers: set[str]) -> None:
    assert set(books.numbers(**sent)) == numbers


@pytest.mark.parametrize(
    ("sort", "first", "last"),
    [("date", "late", None), ("-dueDate", "1037", "late"), ("balance", None, None), ("-balance", None, None)],
)
def test_sorting(books: Account, sort: str, first: str | None, last: str | None) -> None:
    listed = books.items("/invoices", sort=sort)
    key = sort.removeprefix("-")
    values = [item[key] for item in listed]
    assert values == sorted(values, reverse=sort.startswith("-"))
    assert first is None or listed[0]["number"] == first
    assert last is None or listed[-1]["number"] == last


def test_an_invoice_without_a_due_date_is_never_late(account: Account, intuit: Any) -> None:
    raw = invoice("no date")
    del raw["DueDate"]
    intuit.put("Invoice", "140", **raw)
    account.connect()
    assert account.numbers(status="overdue") == []
    assert account.numbers(due_to="2030-01-01") == ["1037"]
    assert set(account.numbers(status="open")) == {"1037", "no date"}


def test_pages_follow_the_cursor(books: Account) -> None:
    numbers: list[str] = []
    cursor: dict[str, str] = {}
    while True:
        page = books.read("/invoices", limit=2, sort="-balance", **cursor)
        numbers += [item["number"] for item in page["items"]]
        if not page["next_cursor"]:
            break
        cursor = {"cursor": page["next_cursor"]}
    assert sorted(numbers) == ["1037", "late", "paid", "partly", "voided"]


@pytest.mark.parametrize(
    ("sent", "answered"),
    [
        ({"customer": "Nobody"}, 404),
        ({"custmer": "1"}, 400),
        ({"due_to": "tomorrow"}, 400),
        ({"due_to": "2026-02-30"}, 400),
        ({"date_from": "20260101"}, 400),
        ({"updated_since": "2026-01-05T00:00:00"}, 400),
        ({"updated_since": "0"}, 400),
        ({"updated_since": "0001-01-01T00:00:00+05:00"}, 400),
        ({"updated_since": "9999-12-31T23:59:59-05:00"}, 400),
        ({"q": " "}, 400),
        ({"q": "a\x00b"}, 400),
        ({"customer": "a\x00b"}, 400),
        ({"status": "late"}, 422),
        ({"min_balance": "nan"}, 422),
        ({"sort": "total"}, 422),
    ],
)
def test_bad_filters_are_refused(books: Account, sent: dict[str, str], answered: int) -> None:
    error = books.refused("/invoices", answered, **sent)
    assert error["code"] in {"invalid_request", "not_found", "validation_failed"}


def test_an_invoice_is_stored_with_its_lines(account: Account, intuit: Any) -> None:
    bundle = {
        "DetailType": "GroupLineDetail",
        "Amount": 45.0,
        "GroupLineDetail": {
            "Line": [
                {
                    "DetailType": "SalesItemLineDetail",
                    "Amount": 45.0,
                    "SalesItemLineDetail": {"ItemRef": ref("7", "Pump"), "Qty": 3, "UnitPrice": 15.0},
                }
            ]
        },
    }
    intuit.put(
        "Invoice",
        "150",
        **invoice(
            "lines",
            PrivateNote="Margin is thin",
            BillEmail={"Address": "diner@example.com"},
            CustomerMemo={"value": "Thank you."},
            LinkedTxn=[{"TxnId": "163", "TxnType": "Payment"}, {"TxnId": "9", "TxnType": "Estimate"}],
            Line=[
                {
                    "DetailType": "SalesItemLineDetail",
                    "Description": "Rock fountain",
                    "Amount": 275.0,
                    "SalesItemLineDetail": {"ItemRef": ref("5", "Rock Fountain"), "Qty": 1, "UnitPrice": 275.0},
                },
                bundle,
                {"DetailType": "SubTotalLineDetail", "Amount": 320.0, "SubTotalLineDetail": {}},
            ],
        ),
    )
    account.connect()
    stored = account.read("/invoices/150")
    assert stored["email"] == "diner@example.com"
    assert stored["message"] == "Thank you."
    assert stored["paymentIds"] == ["163"]
    assert [(line["type"], line["itemName"], line["quantity"], line["unitPrice"], line["amount"]) for line in stored["lines"]] == [
        ("SalesItem", "Rock Fountain", 1, 275.0, 275.0),
        ("SalesItem", "Pump", 3, 15.0, 45.0),
    ]
    assert "Margin is thin" not in str(stored), "a private note is not for every reader of the API"


def test_a_private_note_that_starts_with_voided_does_not_void_an_invoice(account: Account, intuit: Any) -> None:
    intuit.put("Invoice", "151", **invoice("alive", PrivateNote="Voided the first one, this is the new one"))
    account.connect()
    assert account.read("/invoices/151")["status"] == "open"


def test_a_record_without_times_can_be_stored(account: Account, intuit: Any) -> None:
    intuit.put("Item", "5", Name="Pump")
    intuit.records["Item"]["5"]["MetaData"] = {"LastUpdatedTime": "", "CreateTime": None}
    account.connect()
    stored = account.read("/items/5")
    assert (stored["createdAt"], stored["updatedAt"]) == (None, None)


def test_payments(account: Account, intuit: Any) -> None:
    applied = [{"Amount": 55.0, "LinkedTxn": [{"TxnId": "130", "TxnType": "Invoice"}]}]
    intuit.put(
        "Payment", "163", CustomerRef=ref(*DINER), TxnDate="2026-01-03", TotalAmt=65.0, UnappliedAmt=10.0, Line=applied
    )
    intuit.put("Payment", "164", CustomerRef=ref(*DINER), TxnDate="2025-12-03", TotalAmt=20.0, UnappliedAmt=0)
    intuit.put("Payment", "165", CustomerRef=ref(*DINER), TxnDate="2025-12-04", TotalAmt=0, PrivateNote="Voided")
    account.connect()
    assert [item["id"] for item in account.items("/payments")] == ["163", "165", "164"]
    assert account.ids("/payments", unapplied=True) == {"163"}
    assert account.ids("/payments", unapplied=False) == {"164", "165"}
    assert account.ids("/payments", voided=True) == {"165"}
    assert account.ids("/payments", customer="Red Rock Diner", date_from="2026-01-01") == {"163"}
    assert account.read("/payments/163")["appliedTo"] == [{"type": "Invoice", "id": "130", "amount": 55.0}]


def test_bills(account: Account, intuit: Any) -> None:
    intuit.put("Vendor", "46", DisplayName="Norton Lumber", Balance=103.55)
    line = {
        "DetailType": "AccountBasedExpenseLineDetail",
        "Amount": 103.55,
        "AccountBasedExpenseLineDetail": {"AccountRef": ref("64", "Job Materials")},
    }
    bill = {"VendorRef": ref("46", "Norton Lumber"), "TxnDate": "2025-12-01", "TotalAmt": 103.55, "Line": [line]}
    intuit.put("Bill", "25", **bill, DueDate="2026-01-02", Balance=103.55)
    intuit.put("Bill", "26", **bill, DueDate="2026-03-02", Balance=103.55)
    intuit.put("Bill", "27", **bill, DueDate="2026-01-02", Balance=0)
    account.connect()
    assert account.ids("/bills", status="overdue") == {"25"}
    assert account.ids("/bills", vendor="Norton Lumber", status="open") == {"25", "26"}
    assert account.ids("/bills", status="paid") == {"27"}
    [line_out] = account.read("/bills/25")["lines"]
    assert (line_out["type"], line_out["accountName"]) == ("AccountBasedExpense", "Job Materials")
    assert account.refused("/bills", 404, vendor="Nobody")["hint"] == "Search the vendors with q to find the id."


def test_lists_keep_inactive_records(account: Account, intuit: Any) -> None:
    intuit.put("Customer", "3", DisplayName="Old Customer", Active=False)
    intuit.put("Item", "5", Name="Pump", FullyQualifiedName="Fountains:Pump", Sku="P-1", Type="Inventory", QtyOnHand=0)
    intuit.put("Item", "6", Name="Hours", Type="Service", Active=False)
    intuit.put("Account", "35", Name="Checking", AccountType="Bank", Classification="Asset", CurrentBalance=1201.0)
    intuit.put("Account", "79", Name="Sales", AccountType="Income", Classification="Revenue")
    account.connect()
    assert account.ids("/customers") == {"1", "3"}
    assert account.ids("/customers", active=False) == {"3"}
    assert account.ids("/customers", min_balance=50) == {"1"}
    assert account.ids("/items", type="Service") == {"6"}
    assert account.ids("/items", sku="P-1") == {"5"}
    assert account.read("/items/5")["quantityOnHand"] == 0
    assert account.read("/items/6")["quantityOnHand"] is None
    assert account.ids("/accounts", classification="Asset") == {"35"}
    assert account.ids("/accounts", type="Bank") == {"35"}
    assert account.read("/accounts/35")["balance"] == 1201.0


def test_a_live_read_is_current(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.put("Invoice", "130", Balance=0)
    assert account.read("/invoices/130")["status"] == "open"
    assert account.read("/invoices/130", live=True)["status"] == "paid"


def test_an_unknown_record(account: Account) -> None:
    account.connect()
    assert "live=true" in account.refused("/invoices/999", 404)["hint"]
    assert account.refused("/invoices/999", 404, live=True)["message"] == "QuickBooks has no invoice 999."
    account.refused("/invoices/..%2F..%2Fquery", 404)
    account.refused("/invoices/abc", 422, live=True)


def test_provider_limits_are_handed_back(account: Account, intuit: Any, waits: list[float]) -> None:
    account.connect()
    intuit.fault("/invoice/130", 429, "003001", "ThrottleExceeded", headers={"Retry-After": "30"})
    response = account.call("/invoices/130", live=True)
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "30"
    assert response.json()["error"]["code"] == "rate_limited"
    assert waits == []


def test_a_limit_without_a_time_means_a_minute(account: Account, intuit: Any) -> None:
    account.connect()
    intuit.answer("/invoice/130", 429, {})
    assert account.call("/invoices/130", live=True).headers["Retry-After"] == "60"


def test_a_short_wait_is_waited_out(account: Account, intuit: Any, waits: list[float]) -> None:
    account.connect()
    intuit.answer("/invoice/130", 429, {}, {"Retry-After": "2"})
    intuit.answer("/invoice/130", 503, b"<html>busy</html>")
    assert account.read("/invoices/130", live=True)["number"] == "1037"
    assert waits == [2.0, 2.0]


@pytest.mark.parametrize(
    ("status", "code", "kind", "answered", "error"),
    [
        (403, "5020", "ValidationFault", 403, "provider_scope_missing"),
        (400, "5020", "ValidationFault", 403, "provider_scope_missing"),
        (200, "120", "AuthorizationFault", 403, "provider_scope_missing"),
        (403, "6190", "ValidationFault", 400, "invalid_request"),
        (400, "2020", "ValidationFault", 400, "invalid_request"),
        (400, "3001", "ValidationFault", 429, "rate_limited"),
        (500, "10000", "SystemFault", 503, "service_unavailable"),
        (200, "10000", "SystemFault", 503, "service_unavailable"),
    ],
)
def test_faults_become_shared_errors(
    account: Account, intuit: Any, status: int, code: str, kind: str, answered: int, error: str
) -> None:
    account.connect()
    intuit.fault("/invoice/130", status, code, kind=kind, times=4)
    assert account.refused("/invoices/130", answered, live=True)["code"] == error
