"""Which QuickBooks records are synced, and where each one is stored."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .parse import (
    parse_account,
    parse_bill,
    parse_customer,
    parse_invoice,
    parse_item,
    parse_payment,
    parse_vendor,
)
from .resources import ACCOUNT, BILL, CUSTOMER, INVOICE, ITEM, PAYMENT, VENDOR


@dataclass(frozen=True)
class Entity:
    """One kind of record. ``name`` is what QuickBooks calls it."""

    name: str
    resource: str
    parse: Callable[[dict[str, Any]], dict[str, Any]]
    # Customers, vendors, items and accounts are lists; the others are transactions. QuickBooks leaves
    # inactive list records out of a query unless they are asked for, and keeps a running balance or
    # stock on them.
    is_list: bool = False


ENTITIES = (
    Entity("Customer", CUSTOMER, parse_customer, is_list=True),
    Entity("Vendor", VENDOR, parse_vendor, is_list=True),
    Entity("Item", ITEM, parse_item, is_list=True),
    Entity("Account", ACCOUNT, parse_account, is_list=True),
    Entity("Invoice", INVOICE, parse_invoice),
    Entity("Payment", PAYMENT, parse_payment),
    Entity("Bill", BILL, parse_bill),
)
BY_RESOURCE = {entity.resource: entity for entity in ENTITIES}
