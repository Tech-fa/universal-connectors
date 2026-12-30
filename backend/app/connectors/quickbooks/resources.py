"""QuickBooks resource declarations: invoices, payments, bills, customers, vendors, items and accounts."""

from __future__ import annotations

from typing import Any

from app.kit import FilterableField, ResourceType

SLUG = "quickbooks"
INVOICE = "quickbooks.invoice"
PAYMENT = "quickbooks.payment"
BILL = "quickbooks.bill"
CUSTOMER = "quickbooks.customer"
VENDOR = "quickbooks.vendor"
ITEM = "quickbooks.item"
ACCOUNT = "quickbooks.account"

Properties = dict[str, dict[str, Any]]


def _field(kind: str | list[str], description: str, example: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, "examples": [example]}


def _objects(properties: Properties, description: str) -> dict[str, Any]:
    example = {name: item["examples"][0] for name, item in properties.items()}
    return {
        "type": "array",
        "items": {"type": "object", "properties": properties},
        "description": description,
        "examples": [[example]],
    }


LINE_PROPERTIES: Properties = {
    "type": _field(
        "string",
        "What QuickBooks calls the line, such as SalesItem, Discount, Description, AccountBasedExpense or"
        " ItemBasedExpense. The amount of a Discount line is taken off the total.",
        "SalesItem",
    ),
    "description": _field("string", "The text of the line.", "Rock fountain"),
    "amount": _field("number", "The amount of the line, before tax.", 275.0),
    "quantity": _field(["number", "null"], "How many, or null when the line has no quantity.", 1),
    "unitPrice": _field(["number", "null"], "The price of one, or null when the line has none.", 275.0),
    "itemId": _field("string", "The product or service, or empty.", "5"),
    "itemName": _field("string", "The name of the product or service, or empty.", "Rock Fountain"),
    "accountId": _field("string", "The account of an expense line, or empty.", ""),
    "accountName": _field("string", "The name of that account, or empty.", ""),
}

APPLIED_PROPERTIES: Properties = {
    "type": _field("string", "What the money was applied to, such as Invoice or CreditMemo.", "Invoice"),
    "id": _field("string", "The QuickBooks id of that invoice or other transaction.", "130"),
    "amount": _field("number", "How much was applied to it.", 55.0),
}

_ID = _field("string", "The QuickBooks id. It is unique within one kind of record.", "130")
_CURRENCY = _field(
    "string",
    "The currency of the amounts, ISO 4217. Empty when QuickBooks names none; the amounts are then in the home"
    " currency of the company.",
    "USD",
)
_CREATED = _field(["string", "null"], "When it was made in QuickBooks, ISO 8601.", "2026-01-02T09:30:00-08:00")
_UPDATED = _field(["string", "null"], "When it last changed in QuickBooks, ISO 8601.", "2026-01-02T09:30:00-08:00")
_ACTIVE = _field("boolean", "False when it was made inactive in QuickBooks.", True)
_TIMES: Properties = {"createdAt": _CREATED, "updatedAt": _UPDATED}

INVOICE_PROPERTIES: Properties = {
    "id": _ID,
    "number": _field("string", "The invoice number the customer sees, or empty.", "1037"),
    "status": _field(
        "string",
        "open when something is still owed, paid when nothing is, or voided. A partly paid or overdue invoice is"
        " open.",
        "open",
    ),
    "date": _field("string", "The date of the invoice, YYYY-MM-DD.", "2026-01-02"),
    "dueDate": _field("string", "When payment is due, YYYY-MM-DD, or empty.", "2026-02-01"),
    "customerId": _field("string", "The customer.", "24"),
    "customerName": _field("string", "The name of the customer.", "Sonnenschein Family Store"),
    "email": _field("string", "Where the invoice is sent, or empty.", "family@example.com"),
    "total": _field("number", "The total with tax. 0 when voided.", 362.07),
    "balance": _field("number", "What is still owed.", 362.07),
    "currency": _CURRENCY,
    "message": _field("string", "The message the customer sees on the invoice, or empty.", "Thank you."),
    "paymentIds": {
        "type": "array",
        "items": {"type": "string"},
        "description": "The payments applied to this invoice.",
        "examples": [["163"]],
    },
    "lines": _objects(LINE_PROPERTIES, "The lines of the invoice. Subtotals are left out."),
    **_TIMES,
}

BILL_PROPERTIES: Properties = {
    "id": _ID,
    "number": _field("string", "The number on the vendor's bill, or empty.", "A-17"),
    "status": _field(
        "string",
        "open when something is still owed, paid when nothing is, or voided. A partly paid or overdue bill is open.",
        "open",
    ),
    "date": _field("string", "The date of the bill, YYYY-MM-DD.", "2026-01-02"),
    "dueDate": _field("string", "When payment is due, YYYY-MM-DD, or empty.", "2026-02-01"),
    "vendorId": _field("string", "The vendor.", "46"),
    "vendorName": _field("string", "The name of the vendor.", "Norton Lumber"),
    "total": _field("number", "The total with tax. 0 when voided.", 103.55),
    "balance": _field("number", "What is still owed.", 103.55),
    "currency": _CURRENCY,
    "memo": _field("string", "The private memo on the bill, or empty.", "Decking"),
    "lines": _objects(LINE_PROPERTIES, "The lines of the bill. Subtotals are left out."),
    **_TIMES,
}

PAYMENT_PROPERTIES: Properties = {
    "id": _ID,
    "date": _field("string", "When the payment was received, YYYY-MM-DD.", "2026-01-16"),
    "customerId": _field("string", "The customer who paid.", "20"),
    "customerName": _field("string", "The name of the customer.", "Red Rock Diner"),
    "total": _field("number", "The amount received. 0 when voided.", 65.0),
    "unapplied": _field("number", "The part that is not applied to an invoice yet.", 10.0),
    "currency": _CURRENCY,
    "reference": _field("string", "The reference or cheque number, or empty.", "1024"),
    "voided": _field("boolean", "True when the payment was voided.", False),
    "appliedTo": _objects(APPLIED_PROPERTIES, "What the money was applied to."),
    **_TIMES,
}

CUSTOMER_PROPERTIES: Properties = {
    "id": _ID,
    "name": _field("string", "The display name. It is unique in the company.", "Red Rock Diner"),
    "company": _field("string", "The company name, or empty.", "Red Rock Diner LLC"),
    "email": _field("string", "The main email address, or empty.", "diner@example.com"),
    "phone": _field("string", "The main phone number, or empty.", "(555) 010-0100"),
    "balance": _field("number", "What the customer owes, without its sub-customers.", 156.0),
    "currency": _CURRENCY,
    "active": _ACTIVE,
    "parentId": _field("string", "The customer this sub-customer or job belongs to, or empty.", ""),
    **_TIMES,
}

VENDOR_PROPERTIES: Properties = {
    "id": _ID,
    "name": _field("string", "The display name. It is unique in the company.", "Norton Lumber"),
    "company": _field("string", "The company name, or empty.", "Norton Lumber Inc."),
    "email": _field("string", "The main email address, or empty.", "lumber@example.com"),
    "phone": _field("string", "The main phone number, or empty.", "(555) 010-0101"),
    "balance": _field("number", "What the company owes the vendor.", 103.55),
    "currency": _CURRENCY,
    "active": _ACTIVE,
    **_TIMES,
}

ITEM_PROPERTIES: Properties = {
    "id": _ID,
    "name": _field("string", "The full name, with the names of its categories.", "Design:Fountains:Rock Fountain"),
    "sku": _field("string", "The SKU, or empty.", "RF-1"),
    "type": _field("string", "Inventory, NonInventory, Service, Category, Group, or another type.", "Inventory"),
    "description": _field("string", "The sales description, or empty.", "Rock fountain"),
    "price": _field("number", "The sales price.", 275.0),
    "cost": _field("number", "What it costs to buy.", 125.0),
    "quantityOnHand": _field(["number", "null"], "The stock, or null when it is not tracked.", 2),
    "active": _ACTIVE,
    **_TIMES,
}

ACCOUNT_PROPERTIES: Properties = {
    "id": _ID,
    "name": _field("string", "The full name, with the names of its parent accounts.", "Job Expenses:Job Materials"),
    "number": _field("string", "The account number in the chart of accounts, or empty.", "5100"),
    "classification": _field("string", "Asset, Liability, Equity, Revenue or Expense.", "Expense"),
    "type": _field("string", "The account type, such as Bank or Accounts Receivable.", "Expense"),
    "subType": _field("string", "The detail type.", "SuppliesMaterials"),
    "balance": _field("number", "The current balance. QuickBooks keeps none for income and expense accounts.", 0),
    "currency": _CURRENCY,
    "active": _ACTIVE,
    **_TIMES,
}


def _resource(
    name: str, properties: Properties, filterable: dict[str, str], searchable: tuple[str, ...]
) -> ResourceType:
    return ResourceType(
        name=name,
        schema={"type": "object", "required": ["id"], "properties": properties},
        filterable_fields=tuple(FilterableField(path=path, type=kind) for path, kind in filterable.items()),
        searchable_fields=searchable,
    )


_OWED = {
    "number": "string",
    "status": "string",
    "date": "string",
    "dueDate": "string",
    "total": "number",
    "balance": "number",
    "updatedAt": "datetime",
}
_NAMED = {"name": "string", "active": "boolean", "balance": "number", "updatedAt": "datetime"}

# Invoices come first: "Sync now" in the web app syncs the first resource.
RESOURCE_TYPES = [
    _resource(INVOICE, INVOICE_PROPERTIES, {**_OWED, "customerId": "string"}, ("number", "customerName", "message")),
    _resource(
        PAYMENT,
        PAYMENT_PROPERTIES,
        {
            "customerId": "string",
            "date": "string",
            "total": "number",
            "unapplied": "number",
            "voided": "boolean",
            "updatedAt": "datetime",
        },
        ("reference", "customerName"),
    ),
    _resource(BILL, BILL_PROPERTIES, {**_OWED, "vendorId": "string"}, ("number", "vendorName", "memo")),
    _resource(CUSTOMER, CUSTOMER_PROPERTIES, {**_NAMED, "parentId": "string"}, ("name", "company", "email")),
    _resource(VENDOR, VENDOR_PROPERTIES, _NAMED, ("name", "company", "email")),
    _resource(
        ITEM,
        ITEM_PROPERTIES,
        {"name": "string", "sku": "string", "type": "string", "active": "boolean", "updatedAt": "datetime"},
        ("name", "sku", "description"),
    ),
    _resource(
        ACCOUNT,
        ACCOUNT_PROPERTIES,
        {**_NAMED, "number": "string", "type": "string", "classification": "string"},
        ("name", "number"),
    ),
]
