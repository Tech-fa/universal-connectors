from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from key_auth import KeyApi, running_key_api
from openapi_quality import documentation_gaps, missing_error_codes, operations

from quickbooks.helpers import Account, invoice, ref

PREFIX = "/quickbooks-integration/{integration_id}"
RECORDS = ("invoices", "payments", "bills", "customers", "vendors", "items", "accounts")
ROUTES = {f"GET {PREFIX}/company"} | {
    f"GET {PREFIX}/{name}{one}" for name in RECORDS for one in ("", "/{record_id}")
}

# What each step tells the agent to send.
SENT: dict[tuple[str, str], dict[str, str]] = {
    ("List overdue invoices", "list_invoices_quickbooks"): {"status": "overdue", "sort": "dueDate"},
    ("List overdue invoices", "read_customer_quickbooks"): {},
    ("See what one customer owes", "list_customers_quickbooks"): {"q": "diner"},
    ("See what one customer owes", "list_invoices_quickbooks"): {"customer": "1", "status": "open"},
    ("See what one customer owes", "list_payments_quickbooks"): {"customer": "1", "unapplied": "true"},
    ("Plan the bills to pay", "list_bills_quickbooks"): {"status": "open", "sort": "dueDate", "due_to": "2026-01-10"},
}
FIND = {"connector": "quickbooks", "status": "active"}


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


def test_the_stored_records_match_the_documented_answers(account: Account, intuit: Any) -> None:
    """A record with nothing filled in still has every documented field, with the documented type."""

    from app.connectors.quickbooks import routes

    models = {
        "invoices": routes.QuickBooksInvoiceOut,
        "payments": routes.QuickBooksPaymentOut,
        "bills": routes.QuickBooksBillOut,
        "customers": routes.QuickBooksCustomerOut,
        "vendors": routes.QuickBooksVendorOut,
        "items": routes.QuickBooksItemOut,
        "accounts": routes.QuickBooksAccountOut,
    }
    for entity in ("Invoice", "Payment", "Bill", "Customer", "Vendor", "Item", "Account"):
        intuit.put(entity, "7")
    account.connect()
    for name, model in models.items():
        record = account.read(f"/{name}/7")
        assert set(record) == set(model.model_fields), name
        model.model_validate(record, strict=True)


def test_the_workflows_work_as_written(account: Account, intuit: Any) -> None:
    from app.connectors.quickbooks.workflows import workflows

    intuit.put("Invoice", "131", **invoice("late", DueDate="2025-12-01"))
    intuit.put("Payment", "163", CustomerRef=ref("1"), TotalAmt=10.0, UnappliedAmt=10.0)
    intuit.put("Bill", "25", VendorRef=ref("46"), DueDate="2026-01-09", TotalAmt=5.0, Balance=5.0)
    account.connect()
    document = account.api.anonymous.get("/openapi.json").json()
    paths = {operation["operationId"]: name.split(" ", 1)[1] for name, operation in operations(document)}
    guide = account.api.anonymous.get("/docs/agents.md").text
    for workflow in workflows:
        assert f"QuickBooks Online: {workflow.name}" in guide
        for step in workflow.steps:
            sent = SENT.get((workflow.name, step.operation_id.split("_integration__")[0]), FIND)
            for name, value in sent.items():
                assert name in step.instruction, f"{workflow.name}: {name}"
                assert name not in {"status", "sort", "unapplied"} or f"{name}={value}" in step.instruction
            url = paths[step.operation_id].replace("{integration_id}", account.id).replace("{record_id}", "1")
            response = account.api.anonymous.get(url, params=sent, headers=account.headers)
            assert response.status_code == 200, f"{workflow.name}: {response.text}"
            assert response.json().get("items", True), f"{workflow.name}: nothing found with {sent}"
