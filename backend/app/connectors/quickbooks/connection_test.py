"""QuickBooks connection test: the grant works, and it opens the company named on the form."""

from __future__ import annotations

from typing import Any

from app.kit import oauth
from app.kit.errors import ApiError

from .client import QuickBooksClient
from .company import OTHER_COMPANY_HINT, is_other_company, other_company_message, remember_company

COMPANY_HINT = (
    "Copy the Company ID from the company you chose when you connected, check that the environment matches your Intuit"
    " keys, then save again. To choose another company, connect again."
)
# What QuickBooks answers when the ID or the environment is wrong. Other errors say nothing about them.
WRONG_COMPANY = frozenset({"provider_scope_missing", "not_found"})


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    if is_other_company(config):
        return _problem("company_id", other_company_message(config), OTHER_COMPANY_HINT)
    try:
        oauth.access_token()
        info = QuickBooksClient(config).company_info()
    except ApiError as exc:
        if exc.code in WRONG_COMPANY:
            return _problem("company_id", exc.message, COMPANY_HINT)
        return _problem("client_id", exc.message, exc.hint or "Connect the account again.")
    remember_company(config, info)
    return {"ok": True}


def _problem(field: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "problems": [{"field": field, "message": message, "hint": hint}]}
