"""Map QuickBooks errors onto the common API error shape."""

from __future__ import annotations

from typing import Any

import httpx

from app.kit.errors import ApiError

SCOPE = "com.intuit.quickbooks.accounting"
# QuickBooks asks to wait 60 seconds after a 429.
RETRY_AFTER_SECONDS = 60.0
MESSAGE_LENGTH = 300

REFUSED_CODES = frozenset({"100", "110", "120", "3100", "5020"})
REFUSED_TYPES = frozenset({"authenticationfault", "authorizationfault", "authentication", "authorization"})
LIMIT_CODES = frozenset({"3001"})
BUSY_CODES = frozenset({"130", "140", "150"})
NOT_FOUND_CODES = frozenset({"610"})
SUBSCRIPTION_CODES = frozenset({"6190"})


def find_fault(payload: Any) -> dict[str, Any] | None:
    """The fault in an answer. QuickBooks also sends one with status 200, and writes it in two ways."""

    if not isinstance(payload, dict):
        return None
    places = [payload, payload.get("QueryResponse")]
    for group in payload.get("CDCResponse") or []:
        if isinstance(group, dict):
            places += [group, *(group.get("QueryResponse") or [])]
    for place in places:
        if isinstance(place, dict):
            fault = place.get("Fault") or place.get("fault")
            if isinstance(fault, dict):
                return fault
    return None


def fault_errors(fault: dict[str, Any] | None) -> list[dict[str, Any]]:
    items = (fault or {}).get("Error") or (fault or {}).get("error") or []
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def fault_codes(fault: dict[str, Any] | None) -> set[str]:
    """The error numbers, without leading zeros."""

    return {str(item.get("code") or "").lstrip("0") for item in fault_errors(fault)}


def is_limited(status: int, fault: dict[str, Any] | None) -> bool:
    return status == 429 or bool(fault_codes(fault) & LIMIT_CODES)


def is_unavailable(status: int, fault: dict[str, Any] | None) -> bool:
    if status >= 500 or fault_codes(fault) & BUSY_CODES:
        return True
    return _fault_type(fault) in {"systemfault", "system", "service"}


def retry_after_seconds(response: httpx.Response) -> float:
    try:
        value = float(response.headers.get("Retry-After") or 0)
    except ValueError:
        return RETRY_AFTER_SECONDS
    return value if value > 0 else RETRY_AFTER_SECONDS


def refused_error(company: str) -> ApiError:
    return ApiError(
        "provider_scope_missing",
        f"QuickBooks refused access to company {company}.",
        hint="Check the company ID and the environment, then connect again as an admin of that company.",
        details={"missing_scope": SCOPE},
    )


def rate_limited_error(retry_after: float) -> ApiError:
    return ApiError(
        "rate_limited",
        "QuickBooks rate-limited the call.",
        hint="Wait for Retry-After, then send the call again.",
        headers={"Retry-After": str(max(1, round(retry_after)))},
    )


def unavailable_error() -> ApiError:
    return ApiError(
        "service_unavailable",
        "QuickBooks did not answer.",
        hint="Wait, then send the call again.",
    )


def map_error(status: int, fault: dict[str, Any] | None, *, company: str, what: str) -> ApiError:
    """Turn a refused call into an error. ``what`` names the thing that was asked for."""

    codes = fault_codes(fault)
    if codes & SUBSCRIPTION_CODES:
        return ApiError(
            "invalid_request",
            "The QuickBooks subscription of this company has ended or has a billing problem.",
            hint="Sign in to QuickBooks and check the subscription, then try again.",
        )
    if status == 404 or codes & NOT_FOUND_CODES:
        return ApiError("not_found", f"QuickBooks has no {what}.", hint="Check the id. It may have been deleted.")
    if status in {401, 403} or codes & REFUSED_CODES or _fault_type(fault) in REFUSED_TYPES:
        return refused_error(company)
    return ApiError(
        "invalid_request",
        _fault_text(fault) or f"QuickBooks answered HTTP {status}.",
        hint="Check the values you sent, then try again.",
    )


def _fault_type(fault: dict[str, Any] | None) -> str:
    return str((fault or {}).get("type") or "").lower()


def _fault_text(fault: dict[str, Any] | None) -> str:
    for item in fault_errors(fault):
        parts = [str(item.get(key) or item.get(key.lower()) or "").strip() for key in ("Message", "Detail")]
        text = ": ".join(dict.fromkeys(part for part in parts if part))
        if text:
            return f"QuickBooks refused the call. {text}"[:MESSAGE_LENGTH]
    return ""
