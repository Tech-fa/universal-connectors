"""Google Calendar connection test: granted scopes, the account, and the chosen calendars."""

from __future__ import annotations

from typing import Any

import httpx

from app.kit import http, oauth, vault
from app.kit.errors import ApiError
from app.kit.vault import VaultError

from .client import READ_SCOPE, CalendarClient
from .form import chosen_calendars
from .parse import parse_calendar
from .sync import MISSING_FIELD, MISSING_MESSAGE, match_calendars, missing_hint

WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events"
CONNECTED_EMAIL = "connected_email"
CONNECTED_TIME_ZONE = "connected_time_zone"


def requested_scopes(settings: dict[str, Any]) -> tuple[str, ...]:
    if settings.get("access") == "read_write":
        return (READ_SCOPE, WRITE_SCOPE)
    return (READ_SCOPE,)


def connected_email() -> str:
    """The address stored when the account was connected, or an empty text."""

    return _saved(CONNECTED_EMAIL)


def connected_time_zone() -> str:
    """The time zone of the main calendar when the connection was last tested, or an empty text."""

    return _saved(CONNECTED_TIME_ZONE)


def _saved(name: str) -> str:
    try:
        stored = vault.get(name)
    except VaultError:
        return ""
    return stored if isinstance(stored, str) else ""


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    try:
        granted = _granted_scopes(oauth.access_token())
        missing = [scope for scope in requested_scopes(config) if scope not in granted]
        if missing:
            return _problem(
                "access",
                f"Google did not grant the required scope {', '.join(missing)}.",
                "Connect again and leave every requested permission ticked.",
            )
        client = CalendarClient()
        primary = client.primary_calendar()
        email = str(primary.get("id") or "")
        calendars = [parse_calendar(raw, synced=False) for raw in client.list_calendars()]
    except ApiError as exc:
        return _problem("client_id", exc.message, exc.hint or "Connect the account again.")
    if not email:
        return _problem(
            "client_id", "Google did not return the connected address.", "Connect the account again."
        )

    stored = connected_email()
    if stored and stored != email:
        return _problem(
            "client_id",
            f"This integration is already connected to {stored}, not {email}.",
            f"Reconnect {stored}, or create a new integration for {email}.",
        )
    vault.set(CONNECTED_EMAIL, email)
    vault.set(CONNECTED_TIME_ZONE, str(primary.get("timeZone") or "UTC"))

    result: dict[str, Any] = {"ok": True, "email": email}
    _ids, not_found = match_calendars(calendars, chosen_calendars(config))
    if not_found:
        result["warnings"] = [
            {"field": MISSING_FIELD, "message": MISSING_MESSAGE, "hint": missing_hint(not_found)}
        ]
    return result


def _granted_scopes(token: str) -> set[str]:
    from app.connectors.google_calendar import TOKENINFO_URL

    try:
        response = http.get(TOKENINFO_URL, params={"access_token": token})
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ApiError(
            "service_unavailable", "Google did not answer.", hint="Wait, then run the test again."
        ) from exc
    if response.status_code >= 400 or not isinstance(payload, dict):
        raise ApiError(
            "integration_disconnected",
            "Google refused the access token.",
            hint="Connect the account again.",
        )
    return set(str(payload.get("scope") or "").split())


def _problem(field: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "problems": [{"field": field, "message": message, "hint": hint}]}
