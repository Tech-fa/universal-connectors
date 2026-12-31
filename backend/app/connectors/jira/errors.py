"""Map Jira errors onto the common API error shape."""

from __future__ import annotations

from typing import Any

import httpx

from app.kit.errors import ApiError

USER = "read:jira-user"
WORK = "read:jira-work"
BOARDS = "read:board-scope:jira-software and read:project:jira"
SPRINTS = "read:sprint:jira-software"
ALL_SCOPES = f"{USER}, {WORK}, read:board-scope:jira-software, read:project:jira and {SPRINTS}"
DEFAULT_WAIT_SECONDS = 60.0
MESSAGE_LENGTH = 300


def wait_seconds(response: httpx.Response) -> float:
    """How long to wait after a 429."""

    try:
        seconds = float(response.headers.get("Retry-After") or 0)
    except ValueError:
        return DEFAULT_WAIT_SECONDS
    return seconds if 0 < seconds < float("inf") else DEFAULT_WAIT_SECONDS


def rate_limited_error(wait: float) -> ApiError:
    return ApiError(
        "rate_limited",
        "Jira rate-limited the call.",
        hint="Wait for Retry-After, then send the call again.",
        headers={"Retry-After": str(max(1, round(wait)))},
    )


def unavailable_error() -> ApiError:
    return ApiError("service_unavailable", "Jira did not answer.", hint="Wait, then send the call again.")


def site_error(site: str) -> ApiError:
    return ApiError(
        "invalid_request",
        f"There is no Jira Cloud site at {site}.",
        hint="Copy the address from the browser while Jira is open, such as example.atlassian.net.",
    )


def map_error(status: int, body: dict[str, Any], *, what: str, scope: str) -> ApiError:
    """Turn a refused call into an error. ``scope`` is what the call needs, because Jira does not name it."""

    text = _text_of(body)
    if status == 401 and "scope" in text.lower():
        return ApiError(
            "provider_scope_missing",
            f"The Jira API token does not have the scope {scope}.",
            hint=f"Create a new token with the scopes {ALL_SCOPES}, and save it on the integration.",
            details={"missing_scope": scope},
        )
    if status == 401:
        return ApiError(
            "integration_disconnected",
            "Jira does not accept the email address and API token. The token was revoked, it expired, or it belongs"
            " to another account.",
            hint="Create a new API token with scopes in your Atlassian account and save it on the integration.",
        )
    if status == 403:
        return ApiError(
            "provider_scope_missing",
            f"Jira refused access to the {what}. {text}".rstrip(),
            hint="Use the account of a person who can see it in Jira.",
        )
    if status == 404:
        return ApiError(
            "not_found",
            f"Jira has no {what}, or this account may not see it.",
            hint="Check it in Jira. It may have been deleted.",
        )
    return ApiError(
        "invalid_request",
        f"Jira refused the call. {text}" if text else f"Jira answered HTTP {status}.",
        hint="Check the values you sent, then try again.",
    )


def _text_of(body: dict[str, Any]) -> str:
    messages = body.get("errorMessages")
    fields = body.get("errors")
    texts = [
        *(messages if isinstance(messages, list) else []),
        *(fields.values() if isinstance(fields, dict) else []),
        body.get("message"),
    ]
    return " ".join(str(text) for text in texts if text)[:MESSAGE_LENGTH]
