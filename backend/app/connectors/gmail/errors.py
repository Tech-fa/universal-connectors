"""Map Google Gmail errors onto the common API error shape."""

from __future__ import annotations

from typing import Any

import httpx

from app.kit.errors import ApiError

RECONNECT_HINT = "Reconnect the Gmail account, then try again."
RATE_HINT = "Wait for Retry-After, then send the call again."
NOT_FOUND_HINT = "Check the message id. Gmail has no message with that id."


def google_error_payload(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return error
        return payload
    return {}


def google_reasons(response: httpx.Response) -> set[str]:
    payload = google_error_payload(response)
    reasons: set[str] = set()
    raw_errors = payload.get("errors")
    if isinstance(raw_errors, list):
        for item in raw_errors:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                reasons.add(item["reason"])
    status = payload.get("status")
    if isinstance(status, str):
        reasons.add(status)
    details = payload.get("details")
    if isinstance(details, list):
        for item in details:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                reasons.add(item["reason"])
    error = payload.get("error")
    if isinstance(error, str):
        reasons.add(error)
    message = str(payload.get("message") or "")
    if message:
        reasons.add(message)
    return reasons


def google_message(response: httpx.Response) -> str:
    payload = google_error_payload(response)
    message = payload.get("message")
    if isinstance(message, str) and message:
        return message
    error = payload.get("error")
    if isinstance(error, str) and error:
        return error
    return f"Gmail returned HTTP {response.status_code}."


def is_invalid_grant(response: httpx.Response) -> bool:
    reasons = {item.lower() for item in google_reasons(response)}
    text = google_message(response).lower()
    return "invalid_grant" in reasons or "invalid_grant" in text or "invalid grant" in text


def is_quota_error(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    reasons = {item.lower() for item in google_reasons(response)}
    quota_reasons = {
        "ratelimitexceeded",
        "userratelimitexceeded",
        "quotaexceeded",
        "dailylimitexceeded",
    }
    if reasons & quota_reasons:
        return True
    text = google_message(response).lower()
    return response.status_code == 403 and ("rate limit" in text or "quota" in text)


def is_scope_error(response: httpx.Response) -> bool:
    reasons = {item.lower() for item in google_reasons(response)}
    if reasons & {
        "insufficientpermissions",
        "access_token_scope_insufficient",
        "insufficient_scope",
    }:
        return True
    text = google_message(response).lower()
    return response.status_code in {401, 403} and (
        "insufficient" in text and ("scope" in text or "permission" in text)
    )


def retry_after_seconds(response: httpx.Response, fallback: float) -> float:
    raw = response.headers.get("Retry-After")
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = fallback
        if value > 0:
            return value
    return fallback


def disconnected_error() -> ApiError:
    return ApiError(
        "integration_disconnected",
        "Gmail revoked access or rejected the grant.",
        hint=RECONNECT_HINT,
    )


def scope_missing_error(scope: str) -> ApiError:
    named = scope or "the required Gmail scope"
    return ApiError(
        "provider_scope_missing",
        f"Gmail did not grant the required scope {named}.",
        hint=f"Connect again and grant {named}.",
        details={"missing_scope": named},
    )


def not_found_error(message_id: str | None = None) -> ApiError:
    if message_id:
        text = f"Gmail has no message {message_id}."
    else:
        text = "Gmail has no such message."
    return ApiError("not_found", text, hint=NOT_FOUND_HINT)


def rate_limited_error(retry_after: float) -> ApiError:
    seconds = max(1, int(retry_after) if retry_after >= 1 else 1)
    return ApiError(
        "rate_limited",
        "Gmail rate-limited the call.",
        hint=RATE_HINT,
        headers={"Retry-After": str(seconds)},
    )


def map_gmail_error(
    response: httpx.Response,
    *,
    missing_scope: str,
    message_id: str | None = None,
    retry_after: float = 1.0,
) -> ApiError:
    if is_invalid_grant(response):
        return disconnected_error()
    if is_scope_error(response):
        return scope_missing_error(missing_scope)
    if response.status_code == 401:
        return disconnected_error()
    if is_quota_error(response):
        return rate_limited_error(retry_after_seconds(response, retry_after))
    if response.status_code == 404:
        return not_found_error(message_id)
    return ApiError(
        "invalid_request",
        google_message(response),
        hint="Check the Gmail request, then try again.",
    )
