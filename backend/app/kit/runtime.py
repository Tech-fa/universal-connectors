"""Process helpers a connector may use outside a request or a job."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select

from app.db import get_session_factory
from app.integrations.models import Integration
from app.kit.context import get_vault_integration, set_vault_integration
from app.vault import VaultError, decrypt_integration_settings

Clock = Callable[[], datetime]

_clock: Clock | None = None


@dataclass(frozen=True)
class ConnectorIntegrationInfo:
    """One saved integration a connector background task may use."""

    id: UUID
    connector_slug: str
    status: str
    settings: dict[str, Any]
    last_sync_at: datetime | None
    last_error: str | None
    last_test: dict[str, Any] | None


def now() -> datetime:
    """Current UTC time. Tests may replace the clock."""

    if _clock is not None:
        return _clock()
    return datetime.now(timezone.utc)


def set_clock(clock: Clock | None) -> None:
    """Replace the clock. Pass None to use the real clock again."""

    global _clock
    _clock = clock


def list_integrations(connector_slug: str) -> list[ConnectorIntegrationInfo]:
    """Return saved integrations of this connector whose settings can be read.

    One integration whose secrets cannot be decrypted is left out, so it does
    not hide the others.
    """

    readable, _unreadable = _load_integrations(connector_slug)
    return readable


def unreadable_integration_ids(connector_slug: str) -> list[UUID]:
    """Return ids of saved integrations of this connector whose settings cannot be read."""

    _readable, unreadable = _load_integrations(connector_slug)
    return unreadable


def _load_integrations(
    connector_slug: str,
) -> tuple[list[ConnectorIntegrationInfo], list[UUID]]:
    session = get_session_factory()()
    try:
        rows = session.scalars(
            select(Integration).where(Integration.connector_slug == connector_slug)
        ).all()
        found: list[ConnectorIntegrationInfo] = []
        unreadable: list[UUID] = []
        for row in rows:
            try:
                settings = decrypt_integration_settings(row.id, row.settings, row.connector_slug)
            except VaultError:
                unreadable.append(row.id)
                continue
            found.append(
                ConnectorIntegrationInfo(
                    id=row.id,
                    connector_slug=row.connector_slug,
                    status=row.status,
                    settings=settings,
                    last_sync_at=row.last_sync_at,
                    last_error=row.last_error,
                    last_test=dict(row.last_test) if isinstance(row.last_test, dict) else None,
                )
            )
        return found, unreadable
    finally:
        session.close()


@contextmanager
def bind(integration_id: UUID) -> Iterator[None]:
    """Bind vault and OAuth helpers to one integration, then restore the earlier binding."""

    previous: UUID | None
    try:
        previous = get_vault_integration()
    except VaultError:
        previous = None
    set_vault_integration(integration_id)
    try:
        yield
    finally:
        set_vault_integration(previous)


def note_warning(integration_id: UUID, *, field: str, message: str, hint: str) -> None:
    """Show a warning on the integration without changing its status."""

    with get_session_factory().begin() as session:
        integration = session.get(Integration, integration_id)
        if integration is None:
            return
        if integration.status != "error":
            integration.last_error = message
        current: dict[str, Any] = (
            dict(integration.last_test) if isinstance(integration.last_test, dict) else {"ok": True}
        )
        raw_warnings = current.get("warnings")
        existing = raw_warnings if isinstance(raw_warnings, list) else []
        warnings = [
            item
            for item in existing
            if isinstance(item, dict) and item.get("field") != field
        ]
        warnings.append({"field": field, "message": message, "hint": hint})
        current["warnings"] = warnings
        if "ok" not in current:
            current["ok"] = True
        integration.last_test = current


def clear_warning(integration_id: UUID, *, field: str, message: str | None = None) -> None:
    """Remove a warning this connector wrote, and clear last_error when it matches.

    If another warning is still on the integration, last_error is set to that
    warning so the dashboard keeps showing it.
    """

    with get_session_factory().begin() as session:
        integration = session.get(Integration, integration_id)
        if integration is None:
            return
        current: dict[str, Any] | None = (
            dict(integration.last_test) if isinstance(integration.last_test, dict) else None
        )
        remaining: list[Any] = []
        if current is not None:
            raw_warnings = current.get("warnings")
            existing = raw_warnings if isinstance(raw_warnings, list) else []
            remaining = [
                item
                for item in existing
                if isinstance(item, dict) and item.get("field") != field
            ]
            if remaining:
                current["warnings"] = remaining
            else:
                current.pop("warnings", None)
            integration.last_test = current
        if message is None or integration.last_error == message:
            if integration.status != "error":
                restored = None
                for item in reversed(remaining):
                    text = item.get("message") if isinstance(item, dict) else None
                    if isinstance(text, str) and text.strip():
                        restored = text
                        break
                integration.last_error = restored
