"""Gmail connection test: profile, granted scopes, and one account per integration."""

from __future__ import annotations

from typing import Any

from app.kit import http, oauth, vault
from app.kit.vault import VaultError

CONNECTED_EMAIL = "connected_email"


def requested_scopes(settings: dict[str, Any]) -> tuple[str, ...]:
    access = settings.get("access") or "read_only"
    if access == "read_write":
        return ("gmail.modify", "gmail.send")
    return ("gmail.readonly",)


def _scope_names(raw: str) -> set[str]:
    names: set[str] = set()
    for item in raw.split():
        names.add(item.rsplit("/", 1)[-1])
    return names


def _problem(field: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "problems": [{"field": field, "message": message, "hint": hint}]}


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    from app.connectors.gmail import GMAIL_API_BASE, TOKENINFO_URL

    try:
        token = oauth.access_token()
    except Exception:  # noqa: BLE001 - a missing token is a failed test
        return _problem(
            "client_id",
            "The Gmail account is not connected.",
            "Connect the Google account, then run the test again.",
        )

    info = http.get(TOKENINFO_URL, params={"access_token": token})
    if info.status_code >= 400:
        return _problem(
            "client_id",
            "Google refused the access token.",
            "Connect the account again.",
        )
    payload = info.json() if info.headers.get("content-type", "").startswith("application/json") else {}
    granted = _scope_names(str(payload.get("scope") or ""))
    missing = [scope for scope in requested_scopes(config) if scope not in granted]
    if missing:
        named = ", ".join(missing)
        return _problem(
            "access",
            f"Google did not grant the required scope {named}.",
            "Connect again and leave every requested permission ticked.",
        )

    profile = http.get(
        f"{GMAIL_API_BASE}/gmail/v1/users/me/profile",
        headers={"Authorization": f"Bearer {token}"},
    )
    if profile.status_code >= 400:
        return _problem(
            "client_id",
            "Gmail refused the profile request.",
            "Connect the account again.",
        )
    body = profile.json()
    email = body.get("emailAddress") if isinstance(body, dict) else None
    if not isinstance(email, str) or not email:
        return _problem(
            "client_id",
            "Gmail did not return the connected address.",
            "Connect the account again.",
        )

    try:
        stored = vault.get(CONNECTED_EMAIL)
    except VaultError:
        stored = None
    if isinstance(stored, str) and stored and stored != email:
        return _problem(
            "client_id",
            f"This integration is already connected to {stored}, not {email}.",
            f"Reconnect {stored}, or create a new integration for {email}.",
        )

    vault.set(CONNECTED_EMAIL, email)
    return {"ok": True}
