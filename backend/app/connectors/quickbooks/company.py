"""The QuickBooks company an integration holds."""

from __future__ import annotations

import json
from typing import Any

from app.kit import vault
from app.kit.errors import ApiError
from app.kit.vault import VaultError

COMPANY = "connected_company"
OTHER_COMPANY_HINT = "Put the first company ID back, or create a new integration for the other company."


def company_id(settings: dict[str, Any]) -> str:
    """The digits of the company ID. QuickBooks shows it with spaces."""

    return "".join(character for character in str(settings.get("company_id") or "") if character.isdigit())


def environment(settings: dict[str, Any]) -> str:
    return "sandbox" if settings.get("environment") == "sandbox" else "production"


def connected_company() -> dict[str, str]:
    """The company stored when the account was first connected, or an empty object."""

    try:
        stored = json.loads(str(vault.get(COMPANY)))
    except (VaultError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def remember_company(settings: dict[str, Any], info: dict[str, Any]) -> None:
    company = {
        "id": company_id(settings),
        "environment": environment(settings),
        "name": str(info.get("CompanyName") or ""),
        "country": str(info.get("Country") or ""),
    }
    vault.set(COMPANY, json.dumps(company))


def is_other_company(settings: dict[str, Any]) -> bool:
    """True when the form names another company than the one that was connected."""

    known = connected_company()
    return bool(known) and (known["id"], known["environment"]) != (company_id(settings), environment(settings))


def other_company_message(settings: dict[str, Any]) -> str:
    known = connected_company()
    return (
        f"This integration holds company {known['id']} ({known['environment']}),"
        f" not {company_id(settings)} ({environment(settings)})."
    )


def require_connected_company(settings: dict[str, Any]) -> None:
    """Refuse to mix two companies. The form can be changed after the first one was stored."""

    if not connected_company():
        raise ApiError(
            "integration_not_ready",
            "No QuickBooks company is connected yet.",
            hint="Check the company ID on the form, then connect again.",
        )
    if is_other_company(settings):
        raise ApiError("invalid_request", other_company_message(settings), hint=OTHER_COMPANY_HINT)
