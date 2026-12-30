"""QuickBooks read endpoints: the company, transactions, and lists. No endpoint changes QuickBooks."""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field, create_model
from starlette.datastructures import QueryParams

from app.kit import (
    PageOf,
    PageParams,
    endpoint_docs,
    get_connector_integration,
    get_connector_settings,
    runtime,
    store,
)
from app.kit.errors import ApiError

from .client import QuickBooksClient
from .company import connected_company, require_connected_company
from .entities import BY_RESOURCE
from .parse import read_moment
from .resources import (
    ACCOUNT,
    ACCOUNT_PROPERTIES,
    APPLIED_PROPERTIES,
    BILL,
    BILL_PROPERTIES,
    CUSTOMER,
    CUSTOMER_PROPERTIES,
    INVOICE,
    INVOICE_PROPERTIES,
    ITEM,
    ITEM_PROPERTIES,
    LINE_PROPERTIES,
    PAYMENT,
    PAYMENT_PROPERTIES,
    RESOURCE_TYPES,
    SLUG,
    VENDOR,
    VENDOR_PROPERTIES,
)

router = APIRouter()

DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
# One filter: the query parameter, the stored field it compares, and the value that was sent.
Wanted = tuple[str, str, Any]

STORE_FRESHNESS = (
    "The answer is as fresh as the last sync, which runs every 15 minutes. Start one sooner with"
    " `POST /api/integrations/{id}/sync`."
)
BALANCE_FRESHNESS = (
    "A balance that moved because of an invoice, bill or payment can be up to a day old. Read one record with"
    " `live=true` for the current one."
)
NO_WRITES = "None. It only reads what is stored here."
LIST_ERRORS = {
    "invalid_limit": "limit is not from 1 to 500.",
    "invalid_cursor": "cursor is not one that this list returned.",
    "not_found": "The resource is not available.",
}
QUICKBOOKS_ERRORS = {
    "rate_limited": "QuickBooks asked to wait after retries.",
    "service_unavailable": "QuickBooks did not answer.",
    "integration_disconnected": "Intuit revoked access or rejected the grant.",
    "provider_scope_missing": "QuickBooks refused access to the company.",
    "integration_not_ready": "No company is connected yet.",
}


def _model(name: str, properties: dict[str, Any], **special: Any) -> type[BaseModel]:
    """An answer model from the resource declaration, so the two always agree."""

    types: dict[str, Any] = {"string": str, "boolean": bool, "number": float, "array": list[str]}
    fields: dict[str, Any] = {}
    for key, item in properties.items():
        kind = item["type"]
        declared = types[kind[0]] | None if isinstance(kind, list) else types[kind]
        fields[key] = (special.get(key, declared), Field(description=item["description"], examples=item["examples"]))
    return create_model(name, **fields)


QuickBooksLineOut = _model("QuickBooksLineOut", LINE_PROPERTIES)
QuickBooksAppliedOut = _model("QuickBooksAppliedOut", APPLIED_PROPERTIES)
_Lines: Any = list[QuickBooksLineOut]  # type: ignore[valid-type]
_Applied: Any = list[QuickBooksAppliedOut]  # type: ignore[valid-type]
QuickBooksInvoiceOut = _model("QuickBooksInvoiceOut", INVOICE_PROPERTIES, lines=_Lines)
QuickBooksBillOut = _model("QuickBooksBillOut", BILL_PROPERTIES, lines=_Lines)
QuickBooksPaymentOut = _model("QuickBooksPaymentOut", PAYMENT_PROPERTIES, appliedTo=_Applied)
QuickBooksCustomerOut = _model("QuickBooksCustomerOut", CUSTOMER_PROPERTIES)
QuickBooksVendorOut = _model("QuickBooksVendorOut", VENDOR_PROPERTIES)
QuickBooksItemOut = _model("QuickBooksItemOut", ITEM_PROPERTIES)
QuickBooksAccountOut = _model("QuickBooksAccountOut", ACCOUNT_PROPERTIES)


class QuickBooksCompanyOut(BaseModel):
    id: str = Field(description="The company ID.", examples=["4620816365012345678"])
    environment: str = Field(description="production or sandbox.", examples=["production"])
    name: str = Field(description="The name of the company.", examples=["Larry's Bakery"])
    country: str = Field(description="The country of the company, or empty.", examples=["US"])


RecordId = Annotated[
    str, Path(pattern=r"^[0-9]{1,30}$", description="The QuickBooks id: `id` of an item in the list.", examples=["130"])
]
LiveFlag = Annotated[
    bool, Query(description="When true, read it from QuickBooks instead of the store.", examples=[False])
]
CustomerFilter = Annotated[
    str | None,
    Query(description="Keep those of this customer: the id or the exact name.", examples=["Red Rock Diner"]),
]
VendorFilter = Annotated[
    str | None,
    Query(description="Keep those of this vendor: the id or the exact name.", examples=["Norton Lumber"]),
]
OwedStatus = Literal["open", "overdue", "paid", "voided"]
StatusFilter = Annotated[
    OwedStatus | None,
    Query(
        description="open: something is still owed. overdue: open, and the due date is before today in UTC. paid:"
        " nothing is owed. voided: it was voided.",
        examples=["overdue"],
    ),
]
DueFrom = Annotated[
    str | None, Query(description="Keep those due on this day or later, YYYY-MM-DD.", examples=["2026-01-01"])
]
DueTo = Annotated[
    str | None, Query(description="Keep those due on this day or earlier, YYYY-MM-DD.", examples=["2026-01-31"])
]
DateFrom = Annotated[
    str | None, Query(description="Keep those dated on this day or later, YYYY-MM-DD.", examples=["2026-01-01"])
]
DateTo = Annotated[
    str | None, Query(description="Keep those dated on this day or earlier, YYYY-MM-DD.", examples=["2026-01-31"])
]
MinBalance = Annotated[
    float | None,
    Query(allow_inf_nan=False, description="Keep those with at least this balance.", examples=[100]),
]
MaxBalance = Annotated[
    float | None,
    Query(allow_inf_nan=False, description="Keep those with at most this balance.", examples=[5000]),
]
UpdatedSince = Annotated[
    str | None,
    Query(
        description="Keep those that changed in QuickBooks at this time or later: ISO 8601 with an offset.",
        examples=["2026-01-05T00:00:00Z"],
    ),
]
TextQuery = Annotated[
    str | None, Query(description="Search for these words. See above for the fields.", examples=["fountain"])
]
ActiveFilter = Annotated[
    bool | None, Query(description="Keep the active ones, or with false the inactive ones.", examples=[True])
]
OwedSort = Annotated[
    Literal["date", "-date", "dueDate", "-dueDate", "balance", "-balance"],
    Query(description="The order. A minus sign puts the newest or largest first.", examples=["dueDate"]),
]


@router.get(
    "/company",
    **endpoint_docs(
        summary="Read the connected company",
        what="Returns the company this integration holds, as it was when the account was connected or last tested.",
        when="Use it to confirm which company you are reading. QuickBooks is not called.",
        side_effects=NO_WRITES,
        errors={"integration_not_ready": "No company is connected yet."},
        response=QuickBooksCompanyOut,
    ),
)
def read_company() -> dict[str, str]:
    company = connected_company()
    if not company:
        raise ApiError(
            "integration_not_ready", "No QuickBooks company is connected yet.", hint="Connect the account first."
        )
    return company


def _list_docs(
    *, summary: str, what: str, when: str, response: Any, bad_request: str, not_found: str = "", stale: str = ""
) -> dict[str, Any]:
    errors = {**LIST_ERRORS, "invalid_request": f"A parameter is unknown, {bad_request}"}
    if not_found:
        errors["not_found"] = not_found
    freshness = f"{STORE_FRESHNESS} {stale}".strip()
    return endpoint_docs(
        summary=summary,
        what=what,
        when=f"{when} {freshness}",
        side_effects=NO_WRITES,
        errors=errors,
        response=PageOf[response],
    )


def _one_docs(*, thing: str, response: type[BaseModel], stale: str = "") -> dict[str, Any]:
    return endpoint_docs(
        summary=f"Read one {thing}",
        what=f"Returns one stored {thing}. `live=true` reads it from QuickBooks.",
        when=f"Use the store by default. Send `live=true` when the stored copy may be out of date. {STORE_FRESHNESS}"
        f" {stale}".rstrip(),
        side_effects="None. A live read calls QuickBooks and does not write the store.",
        errors={
            "not_found": f"No {thing} with this id is stored, or on a live read QuickBooks has none or it was deleted.",
            "invalid_request": "On a live read, the form names another company than the connected one, or its"
            " QuickBooks subscription has ended.",
            **QUICKBOOKS_ERRORS,
        },
        response=response,
    )


@router.get(
    "/invoices",
    **_list_docs(
        summary="List invoices",
        what="Returns stored invoices with their customer, due date and balance, the newest first unless you send"
        " `sort`. `q` searches the number, the customer name and the message.",
        when="Use it with `status=overdue` or `status=open` to see who owes money. Amounts are in `currency`; do not"
        " add up amounts in different currencies.",
        response=QuickBooksInvoiceOut,
        bad_request="a date or time is not valid, or `q` is empty.",
        not_found="No customer has this id or name.",
    ),
)
def list_invoices(
    request: Request,
    page: PageParams,
    customer: CustomerFilter = None,
    status: StatusFilter = None,
    due_from: DueFrom = None,
    due_to: DueTo = None,
    min_balance: MinBalance = None,
    max_balance: MaxBalance = None,
    date_from: DateFrom = None,
    date_to: DateTo = None,
    updated_since: UpdatedSince = None,
    q: TextQuery = None,
    sort: OwedSort = "-date",
) -> dict[str, Any]:
    return _list(
        request,
        page,
        INVOICE,
        ("customer", "customerId", _named_id(request, CUSTOMER, customer)),
        *_owed_filters(status, due_from, due_to, min_balance, max_balance),
        *_date_filters(date_from, date_to),
        ("updated_since", "updatedAt[gte]", _moment(updated_since)),
        ("q", "q", q),
        ("sort", "sort", sort),
    )


@router.get("/invoices/{record_id}", **_one_docs(thing="invoice", response=QuickBooksInvoiceOut))
def read_invoice(request: Request, record_id: RecordId, live: LiveFlag = False) -> dict[str, Any]:
    return _one(request, INVOICE, record_id, live=live)


@router.get(
    "/payments",
    **_list_docs(
        summary="List payments from customers",
        what="Returns stored payments, the newest first. `appliedTo` names the invoices each one paid. `q` searches"
        " the reference and the customer name.",
        when="Use it to see what came in, or with `unapplied=true` to find money that is not matched to an invoice.",
        response=QuickBooksPaymentOut,
        bad_request="a date or time is not valid, or `q` is empty.",
        not_found="No customer has this id or name.",
    ),
)
def list_payments(
    request: Request,
    page: PageParams,
    customer: CustomerFilter = None,
    date_from: DateFrom = None,
    date_to: DateTo = None,
    unapplied: Annotated[
        bool | None,
        Query(
            description="Keep payments with money that is not applied yet, or with false those without.",
            examples=[True],
        ),
    ] = None,
    voided: Annotated[
        bool | None, Query(description="Keep voided payments, or with false the others.", examples=[False])
    ] = None,
    updated_since: UpdatedSince = None,
    q: TextQuery = None,
) -> dict[str, Any]:
    return _list(
        request,
        page,
        PAYMENT,
        ("customer", "customerId", _named_id(request, CUSTOMER, customer)),
        *_date_filters(date_from, date_to),
        ("unapplied", "unapplied[gt]" if unapplied else "unapplied", None if unapplied is None else 0),
        ("voided", "voided", voided),
        ("updated_since", "updatedAt[gte]", _moment(updated_since)),
        ("q", "q", q),
        sort="-date",
    )


@router.get("/payments/{record_id}", **_one_docs(thing="payment", response=QuickBooksPaymentOut))
def read_payment(request: Request, record_id: RecordId, live: LiveFlag = False) -> dict[str, Any]:
    return _one(request, PAYMENT, record_id, live=live)


@router.get(
    "/bills",
    **_list_docs(
        summary="List bills",
        what="Returns stored bills from vendors with their due date and balance, the newest first unless you send"
        " `sort`. `q` searches the number, the vendor name and the memo.",
        when="Use it with `status=open` and `due_to` to see what must be paid soon. Amounts are in `currency`.",
        response=QuickBooksBillOut,
        bad_request="a date or time is not valid, or `q` is empty.",
        not_found="No vendor has this id or name.",
    ),
)
def list_bills(
    request: Request,
    page: PageParams,
    vendor: VendorFilter = None,
    status: StatusFilter = None,
    due_from: DueFrom = None,
    due_to: DueTo = None,
    min_balance: MinBalance = None,
    max_balance: MaxBalance = None,
    date_from: DateFrom = None,
    date_to: DateTo = None,
    updated_since: UpdatedSince = None,
    q: TextQuery = None,
    sort: OwedSort = "-date",
) -> dict[str, Any]:
    return _list(
        request,
        page,
        BILL,
        ("vendor", "vendorId", _named_id(request, VENDOR, vendor)),
        *_owed_filters(status, due_from, due_to, min_balance, max_balance),
        *_date_filters(date_from, date_to),
        ("updated_since", "updatedAt[gte]", _moment(updated_since)),
        ("q", "q", q),
        ("sort", "sort", sort),
    )


@router.get("/bills/{record_id}", **_one_docs(thing="bill", response=QuickBooksBillOut))
def read_bill(request: Request, record_id: RecordId, live: LiveFlag = False) -> dict[str, Any]:
    return _one(request, BILL, record_id, live=live)


@router.get(
    "/customers",
    **_list_docs(
        summary="List customers",
        what="Returns stored customers by name, inactive ones too. `q` searches the name, company and email address.",
        when="Use it to find a customer id, or with `min_balance` to see who owes the most.",
        response=QuickBooksCustomerOut,
        bad_request="a time is not valid, or `q` is empty.",
        stale=BALANCE_FRESHNESS,
    ),
)
def list_customers(
    request: Request,
    page: PageParams,
    active: ActiveFilter = None,
    min_balance: MinBalance = None,
    max_balance: MaxBalance = None,
    updated_since: UpdatedSince = None,
    q: TextQuery = None,
) -> dict[str, Any]:
    return _list(
        request, page, CUSTOMER, *_named_filters(active, updated_since, q), *_balance_filters(min_balance, max_balance)
    )


@router.get(
    "/customers/{record_id}", **_one_docs(thing="customer", response=QuickBooksCustomerOut, stale=BALANCE_FRESHNESS)
)
def read_customer(request: Request, record_id: RecordId, live: LiveFlag = False) -> dict[str, Any]:
    return _one(request, CUSTOMER, record_id, live=live)


@router.get(
    "/vendors",
    **_list_docs(
        summary="List vendors",
        what="Returns stored vendors by name, inactive ones too. `q` searches the name, company and email address.",
        when="Use it to find a vendor id, or with `min_balance` to see who is owed the most.",
        response=QuickBooksVendorOut,
        bad_request="a time is not valid, or `q` is empty.",
        stale=BALANCE_FRESHNESS,
    ),
)
def list_vendors(
    request: Request,
    page: PageParams,
    active: ActiveFilter = None,
    min_balance: MinBalance = None,
    max_balance: MaxBalance = None,
    updated_since: UpdatedSince = None,
    q: TextQuery = None,
) -> dict[str, Any]:
    return _list(
        request, page, VENDOR, *_named_filters(active, updated_since, q), *_balance_filters(min_balance, max_balance)
    )


@router.get("/vendors/{record_id}", **_one_docs(thing="vendor", response=QuickBooksVendorOut, stale=BALANCE_FRESHNESS))
def read_vendor(request: Request, record_id: RecordId, live: LiveFlag = False) -> dict[str, Any]:
    return _one(request, VENDOR, record_id, live=live)


@router.get(
    "/items",
    **_list_docs(
        summary="List products and services",
        what="Returns stored items by name, inactive ones too. `q` searches the name, SKU and description.",
        when="Use it to look up a price, or the item of an invoice line.",
        response=QuickBooksItemOut,
        bad_request="a time is not valid, or `q` is empty.",
        stale=BALANCE_FRESHNESS.replace("balance", "stock count"),
    ),
)
def list_items(
    request: Request,
    page: PageParams,
    type: Annotated[  # noqa: A002 - the name of the query parameter
        str | None, Query(description="Keep items of this type, such as Service or Inventory.", examples=["Service"])
    ] = None,
    sku: Annotated[str | None, Query(description="Keep items with this exact SKU.", examples=["RF-1"])] = None,
    active: ActiveFilter = None,
    updated_since: UpdatedSince = None,
    q: TextQuery = None,
) -> dict[str, Any]:
    return _list(
        request, page, ITEM, *_named_filters(active, updated_since, q), ("type", "type", type), ("sku", "sku", sku)
    )


@router.get("/items/{record_id}", **_one_docs(thing="item", response=QuickBooksItemOut))
def read_item(request: Request, record_id: RecordId, live: LiveFlag = False) -> dict[str, Any]:
    return _one(request, ITEM, record_id, live=live)


@router.get(
    "/accounts",
    **_list_docs(
        summary="List the chart of accounts",
        what="Returns stored accounts by name, inactive ones too. `q` searches the name and number.",
        when="Use it to find an account, or to read the balance of a bank account.",
        response=QuickBooksAccountOut,
        bad_request="a time is not valid, or `q` is empty.",
        stale=BALANCE_FRESHNESS,
    ),
)
def list_accounts(
    request: Request,
    page: PageParams,
    type: Annotated[  # noqa: A002 - the name of the query parameter
        str | None, Query(description="Keep accounts of this type, such as Bank.", examples=["Bank"])
    ] = None,
    classification: Annotated[
        Literal["Asset", "Liability", "Equity", "Revenue", "Expense"] | None,
        Query(description="Keep accounts of this class.", examples=["Asset"]),
    ] = None,
    active: ActiveFilter = None,
    updated_since: UpdatedSince = None,
    q: TextQuery = None,
) -> dict[str, Any]:
    return _list(
        request,
        page,
        ACCOUNT,
        *_named_filters(active, updated_since, q),
        ("type", "type", type),
        ("classification", "classification", classification),
    )


@router.get(
    "/accounts/{record_id}", **_one_docs(thing="account", response=QuickBooksAccountOut, stale=BALANCE_FRESHNESS)
)
def read_account(request: Request, record_id: RecordId, live: LiveFlag = False) -> dict[str, Any]:
    return _one(request, ACCOUNT, record_id, live=live)


def _list(request: Request, page: Any, resource: str, *wanted: Wanted, sort: str = "name") -> dict[str, Any]:
    _refuse_unknown(request, {name for name, _field, _value in wanted})
    _refuse_nul(*request.query_params.values())
    params = [(field, str(value)) for _name, field, value in wanted if value is not None]
    if not any(field == "sort" for field, _value in params):
        params.append(("sort", sort))
    declared = next(item for item in RESOURCE_TYPES if item.name == resource)
    query = store.parse_record_query(QueryParams(params), declared)
    listed = store.list_records(get_connector_integration(request).id, SLUG, resource, query, page)
    return {"items": [item["data"] for item in listed["items"]], "next_cursor": listed["next_cursor"]}


def _one(request: Request, resource: str, record_id: str, *, live: bool) -> dict[str, Any]:
    entity = BY_RESOURCE[resource]
    if live:
        settings = get_connector_settings(request)
        require_connected_company(settings)
        return entity.parse(QuickBooksClient(settings).read_one(entity, record_id))
    try:
        record = store.get_record(get_connector_integration(request).id, SLUG, resource, record_id)
    except ApiError as exc:
        if exc.code != "not_found":
            raise
        raise ApiError(
            "not_found",
            f"No {entity.name.lower()} {record_id} is stored.",
            hint="Send live=true to read it from QuickBooks.",
        ) from exc
    data: dict[str, Any] = record["data"]
    return data


def _owed_filters(
    status: OwedStatus | None,
    due_from: str | None,
    due_to: str | None,
    min_balance: float | None,
    max_balance: float | None,
) -> list[Wanted]:
    filters: list[Wanted] = [
        ("status", "status", "open" if status == "overdue" else status),
        ("due_from", "dueDate[gte]", _day("due_from", due_from)),
        ("due_to", "dueDate[lte]", _day("due_to", due_to)),
        *_balance_filters(min_balance, max_balance),
    ]
    if status == "overdue":
        filters.append(("status", "dueDate[lt]", runtime.now().date().isoformat()))
    if status == "overdue" or due_to is not None:
        # An empty due date sorts before every day.
        filters.append(("status", "dueDate[gt]", ""))
    return filters


def _date_filters(date_from: str | None, date_to: str | None) -> list[Wanted]:
    return [
        ("date_from", "date[gte]", _day("date_from", date_from)),
        ("date_to", "date[lte]", _day("date_to", date_to)),
    ]


def _balance_filters(lowest: float | None, highest: float | None) -> list[Wanted]:
    return [("min_balance", "balance[gte]", lowest), ("max_balance", "balance[lte]", highest)]


def _named_filters(active: bool | None, updated_since: str | None, q: str | None) -> list[Wanted]:
    return [
        ("active", "active", active),
        ("updated_since", "updatedAt[gte]", _moment(updated_since)),
        ("q", "q", q),
    ]


def _named_id(request: Request, resource: str, wanted: str | None) -> str | None:
    """The id of a customer or vendor. An unknown one must not look like one without invoices."""

    if wanted is None:
        return None
    _refuse_nul(wanted)
    integration_id = get_connector_integration(request).id
    text = wanted.strip()
    record = store.get(integration_id, resource, text)
    if record is not None and record["deleted_at"] is None:
        return text
    page: Any = _FirstPage()
    named = store.RecordQuery(filters=(store.Filter("name", "eq", text),))
    for item in store.list_records(integration_id, SLUG, resource, named, page)["items"]:
        return str(item["external_id"])
    thing = BY_RESOURCE[resource].name.lower()
    raise ApiError(
        "not_found",
        f"No {thing} has the id or name {text}.",
        hint=f"Search the {thing}s with q to find the id.",
    )


class _FirstPage:
    limit = 1
    cursor = None


def _day(name: str, text: str | None) -> str | None:
    if text is None:
        return None
    try:
        if DAY.fullmatch(text):
            return date.fromisoformat(text).isoformat()
    except ValueError:
        pass
    raise ApiError("invalid_request", f"{name} must be a day such as 2026-01-31.")


def _moment(text: str | None) -> str | None:
    if text is None:
        return None
    moment = read_moment(text)
    if moment is None:
        raise ApiError(
            "invalid_request",
            "updated_since must be an ISO 8601 time with an offset.",
            hint="Send a time such as 2026-01-05T00:00:00Z. In a URL, write a + as %2B.",
        )
    return moment.isoformat()


def _refuse_unknown(request: Request, filters: set[str]) -> None:
    """A misspelt filter must not quietly return everything."""

    known = {"limit", "cursor", *filters}
    for name in request.query_params:
        if name not in known:
            raise ApiError(
                "invalid_request", f"Unknown query parameter {name}.", details={"allowed": sorted(known)}
            )


def _refuse_nul(*values: str) -> None:
    if any("\x00" in value for value in values):
        raise ApiError("invalid_request", "A value holds a NUL character.", hint="Remove it, then try again.")
