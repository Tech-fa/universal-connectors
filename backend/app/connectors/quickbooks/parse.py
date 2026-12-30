"""Turn QuickBooks records into the stored shapes.

Only the fields below are kept. Tax ids, bank details, addresses and private notes on invoices are
not stored.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

VOIDED_NOTE = "voided"
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
SUBTOTAL = "SubTotalLineDetail"
GROUP = "GroupLineDetail"


def parse_invoice(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        **_owed(raw),
        "customerId": _ref_id(raw, "CustomerRef"),
        "customerName": _ref_name(raw, "CustomerRef"),
        "email": _text(_object(raw, "BillEmail").get("Address")),
        "message": _text(_object(raw, "CustomerMemo").get("value")),
        "paymentIds": [
            _text(link.get("TxnId")) for link in _objects(raw, "LinkedTxn") if link.get("TxnType") == "Payment"
        ],
    }


def parse_bill(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        **_owed(raw),
        "vendorId": _ref_id(raw, "VendorRef"),
        "vendorName": _ref_name(raw, "VendorRef"),
        "memo": _text(raw.get("PrivateNote")),
    }


def parse_payment(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _text(raw.get("Id")),
        "date": _day(raw.get("TxnDate")),
        "customerId": _ref_id(raw, "CustomerRef"),
        "customerName": _ref_name(raw, "CustomerRef"),
        "total": _amount(raw.get("TotalAmt")),
        "unapplied": _amount(raw.get("UnappliedAmt")),
        "currency": _ref_id(raw, "CurrencyRef"),
        "reference": _text(raw.get("PaymentRefNum")),
        "voided": _voided(raw),
        "appliedTo": [
            {
                "type": _text(link.get("TxnType")),
                "id": _text(link.get("TxnId")),
                "amount": _amount(line.get("Amount")),
            }
            for line in _objects(raw, "Line")
            for link in _objects(line, "LinkedTxn")
        ],
        **_times(raw),
    }


def parse_customer(raw: dict[str, Any]) -> dict[str, Any]:
    return {**_contact(raw), "parentId": _ref_id(raw, "ParentRef")}


def parse_vendor(raw: dict[str, Any]) -> dict[str, Any]:
    return _contact(raw)


def parse_item(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _text(raw.get("Id")),
        "name": _text(raw.get("FullyQualifiedName")) or _text(raw.get("Name")),
        "sku": _text(raw.get("Sku")),
        "type": _text(raw.get("Type")),
        "description": _text(raw.get("Description")),
        "price": _amount(raw.get("UnitPrice")),
        "cost": _amount(raw.get("PurchaseCost")),
        "quantityOnHand": _number(raw.get("QtyOnHand")),
        "active": _active(raw),
        **_times(raw),
    }


def parse_account(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _text(raw.get("Id")),
        "name": _text(raw.get("FullyQualifiedName")) or _text(raw.get("Name")),
        "number": _text(raw.get("AcctNum")),
        "classification": _text(raw.get("Classification")),
        "type": _text(raw.get("AccountType")),
        "subType": _text(raw.get("AccountSubType")),
        "balance": _amount(raw.get("CurrentBalance")),
        "currency": _ref_id(raw, "CurrencyRef"),
        "active": _active(raw),
        **_times(raw),
    }


def provider_updated_at(raw: dict[str, Any]) -> datetime | None:
    return read_moment(_object(raw, "MetaData").get("LastUpdatedTime"))


def read_moment(value: Any) -> datetime | None:
    """A time from QuickBooks, or None when it is missing or has no offset."""

    try:
        moment = datetime.fromisoformat(str(value))
        return moment.astimezone(timezone.utc) if moment.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _owed(raw: dict[str, Any]) -> dict[str, Any]:
    """What an invoice and a bill have in common."""

    balance = _amount(raw.get("Balance"))
    status = "voided" if _voided(raw) else "open" if balance else "paid"
    return {
        "id": _text(raw.get("Id")),
        "number": _text(raw.get("DocNumber")),
        "status": status,
        "date": _day(raw.get("TxnDate")),
        "dueDate": _day(raw.get("DueDate")),
        "total": _amount(raw.get("TotalAmt")),
        "balance": balance,
        "currency": _ref_id(raw, "CurrencyRef"),
        "lines": [_line(line) for line in _flat_lines(raw)],
        **_times(raw),
    }


def _contact(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _text(raw.get("Id")),
        "name": _text(raw.get("DisplayName")),
        "company": _text(raw.get("CompanyName")),
        "email": _text(_object(raw, "PrimaryEmailAddr").get("Address")),
        "phone": _text(_object(raw, "PrimaryPhone").get("FreeFormNumber")),
        "balance": _amount(raw.get("Balance")),
        "currency": _ref_id(raw, "CurrencyRef"),
        "active": _active(raw),
        **_times(raw),
    }


def _voided(raw: dict[str, Any]) -> bool:
    """QuickBooks has no status for this: it sets the amounts to 0 and puts Voided before the private note."""

    note = _text(raw.get("PrivateNote")).lower()
    return note.startswith(VOIDED_NOTE) and not _amount(raw.get("TotalAmt"))


def _flat_lines(raw: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The lines, with the lines of a bundle in place of the bundle, and without subtotals."""

    for line in _objects(raw, "Line"):
        if line.get("DetailType") == GROUP:
            yield from _flat_lines(_object(line, GROUP))
        elif line.get("DetailType") != SUBTOTAL:
            yield line


def _line(line: dict[str, Any]) -> dict[str, Any]:
    kind = _text(line.get("DetailType"))
    detail = _object(line, kind)
    return {
        "type": kind.removesuffix("LineDetail"),
        "description": _text(line.get("Description")),
        "amount": _amount(line.get("Amount")),
        "quantity": _number(detail.get("Qty")),
        "unitPrice": _number(detail.get("UnitPrice")),
        "itemId": _ref_id(detail, "ItemRef"),
        "itemName": _ref_name(detail, "ItemRef"),
        "accountId": _ref_id(detail, "AccountRef"),
        "accountName": _ref_name(detail, "AccountRef"),
    }


def _times(raw: dict[str, Any]) -> dict[str, str | None]:
    meta = _object(raw, "MetaData")
    return {"createdAt": _time(meta.get("CreateTime")), "updatedAt": _time(meta.get("LastUpdatedTime"))}


def _time(value: Any) -> str | None:
    """The time as QuickBooks wrote it, or null: the store cannot index a text that is not a time."""

    return str(value) if read_moment(value) else None


def _active(raw: dict[str, Any]) -> bool:
    return raw.get("Active") is not False


def _object(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    return value if isinstance(value, dict) else {}


def _objects(raw: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = raw.get(key)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _ref_id(raw: dict[str, Any], key: str) -> str:
    return _text(_object(raw, key).get("value"))


def _ref_name(raw: dict[str, Any], key: str) -> str:
    return _text(_object(raw, key).get("name"))


def _text(value: Any) -> str:
    # Postgres cannot store a NUL character.
    return "" if value is None else str(value).replace("\x00", "")


def _day(value: Any) -> str:
    text = _text(value)[:10]
    return text if DAY.fullmatch(text) else ""


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _amount(value: Any) -> float | int:
    return _number(value) or 0
