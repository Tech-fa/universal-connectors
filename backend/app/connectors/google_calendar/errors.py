"""Map Google Calendar errors onto the common API error shape."""

from __future__ import annotations

from typing import Any

import httpx

from app.kit.errors import ApiError

RECONNECT_HINT = "Reconnect the Google account, then try again."
QUOTA_REASONS = frozenset(
    {"ratelimitexceeded", "userratelimitexceeded", "quotaexceeded", "dailylimitexceeded"}
)
SCOPE_REASONS = frozenset({"insufficientpermissions", "access_token_scope_insufficient"})
API_OFF_REASONS = frozenset({"accessnotconfigured", "service_disabled"})


def error_body(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    error = payload.get("error") if isinstance(payload, dict) else None
    return error if isinstance(error, dict) else {}


def error_reasons(response: httpx.Response) -> set[str]:
    """Every reason Google names, in lower case."""

    body = error_body(response)
    named: set[str] = set()
    for key in ("errors", "details"):
        items = body.get(key)
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                named.add(item["reason"].lower())
    return named


def is_quota_error(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    return response.status_code == 403 and bool(error_reasons(response) & QUOTA_REASONS)


def retry_after_seconds(response: httpx.Response, fallback: float) -> float:
    try:
        value = float(response.headers.get("Retry-After") or 0)
    except ValueError:
        return fallback
    return value if value > 0 else fallback


def disconnected_error() -> ApiError:
    return ApiError(
        "integration_disconnected",
        "Google revoked access or rejected the grant.",
        hint=RECONNECT_HINT,
    )


def scope_missing_error(scope: str) -> ApiError:
    return ApiError(
        "provider_scope_missing",
        f"Google did not grant the required scope {scope}.",
        hint=f"Connect again and grant {scope}.",
        details={"missing_scope": scope},
    )


def rate_limited_error(retry_after: float) -> ApiError:
    return ApiError(
        "rate_limited",
        "Google Calendar rate-limited the call.",
        hint="Wait for Retry-After, then send the call again.",
        headers={"Retry-After": str(max(1, round(retry_after)))},
    )


def unavailable_error() -> ApiError:
    return ApiError(
        "service_unavailable",
        "Google Calendar did not answer.",
        hint="Wait, then send the call again.",
    )


def map_calendar_error(response: httpx.Response, *, scope: str, what: str) -> ApiError:
    """Turn a failed answer into an error. ``what`` names the thing that was asked for."""

    reasons = error_reasons(response)
    if response.status_code == 401:
        return disconnected_error()
    if response.status_code >= 500:
        return unavailable_error()
    if response.status_code == 403 and reasons & SCOPE_REASONS:
        return scope_missing_error(scope)
    if response.status_code == 403 and reasons & API_OFF_REASONS:
        return ApiError(
            "invalid_request",
            "The Google Calendar API is not enabled in the Google Cloud project.",
            hint="Open APIs & Services → Library in Google Cloud Console, enable the Google Calendar API,"
            " wait a few minutes, then try again.",
        )
    if response.status_code in {403, 404, 410}:
        return ApiError(
            "not_found",
            f"Google Calendar has no {what}, or this account may not read it.",
            hint="Check the id, and that the calendar is shared with the connected account.",
        )
    message = error_body(response).get("message")
    return ApiError(
        "invalid_request",
        message if isinstance(message, str) and message else f"Google answered HTTP {response.status_code}.",
        hint="Check the values you sent, then try again.",
    )
