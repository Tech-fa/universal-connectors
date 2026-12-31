"""Map GitHub errors onto the common API error shape."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

from app.kit.errors import ApiError

PERMISSIONS = "Contents, Issues, Metadata and Pull requests"
NEW_TOKEN = (
    f"Create a new fine-grained token with read-only access to {PERMISSIONS}, and save it on the integration."
)
DEFAULT_WAIT_SECONDS = 60.0
MESSAGE_LENGTH = 300


def is_limited(response: httpx.Response) -> bool:
    """GitHub sends 429 or 403 for its limits, and 403 for a missing permission as well."""

    if response.status_code != 403:
        return response.status_code == 429
    headers = response.headers
    return (
        "Retry-After" in headers
        or headers.get("X-RateLimit-Remaining") == "0"
        or "rate limit" in _text_of(response).lower()
    )


def wait_seconds(response: httpx.Response, now: datetime) -> float:
    """How long GitHub asks to wait, or a minute when it does not say."""

    headers = response.headers
    seconds = _number(headers.get("Retry-After"))
    if not seconds and headers.get("X-RateLimit-Remaining") == "0":
        seconds = _number(headers.get("X-RateLimit-Reset")) - now.timestamp()
    return seconds if 0 < seconds < float("inf") else DEFAULT_WAIT_SECONDS


def rate_limited_error(wait: float) -> ApiError:
    return ApiError(
        "rate_limited",
        "GitHub rate-limited the call.",
        hint="Wait for Retry-After, then send the call again.",
        headers={"Retry-After": str(max(1, round(wait)))},
    )


def unavailable_error() -> ApiError:
    return ApiError("service_unavailable", "GitHub did not answer.", hint="Wait, then send the call again.")


def token_error(expired_at: datetime | None) -> ApiError:
    """The token is refused. ``expired_at`` is set when it is known to have expired."""

    message = "GitHub does not accept the token. It expired or was revoked."
    if expired_at is not None:
        message = f"The GitHub token expired on {expired_at.day} {expired_at:%B %Y}."
    return ApiError("integration_disconnected", message, hint=NEW_TOKEN)


def map_error(response: httpx.Response, *, what: str) -> ApiError:
    """Turn a refused call into an error. ``what`` says what the call reads."""

    text = _text_of(response)
    if response.status_code == 403 and "personal access token" in text.lower():
        # Such as "contents=read", or several ways separated by semicolons.
        needed = response.headers.get("X-Accepted-GitHub-Permissions", "")
        return ApiError(
            "provider_scope_missing",
            f"The GitHub token may not read the {what}. {text}".strip(),
            hint=NEW_TOKEN,
            details={"missing_permission": needed} if needed else None,
        )
    if response.status_code == 403:
        return ApiError(
            "provider_scope_missing",
            f"GitHub refused access to the {what}. {text}".strip(),
            hint="Ask an owner of the organization to approve the token, or select the repository on the token.",
        )
    if response.status_code in {404, 410, 451}:
        return ApiError(
            "not_found",
            f"GitHub has no {what}, or this token may not read it.",
            hint="Check it on GitHub, and that the token has access to the repository.",
        )
    return ApiError(
        "invalid_request",
        f"GitHub refused the call. {text}" if text else f"GitHub answered HTTP {response.status_code}.",
        hint="Check the values you sent, then try again.",
    )


def _number(text: Any) -> float:
    try:
        return float(text or 0)
    except ValueError:
        return 0.0


def _text_of(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    return str(body.get("message") or "")[:MESSAGE_LENGTH] if isinstance(body, dict) else ""
