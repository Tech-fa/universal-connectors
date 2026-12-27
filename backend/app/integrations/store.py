"""Persist integration settings and run the connector connection test."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import update
from sqlalchemy.exc import DataError

from app.connectors.connection import run_connection_test
from app.connectors.registry import get_enabled
from app.db import get_session_factory
from app.integrations.models import Integration
from app.vault import decrypt_integration_settings, store_form_secrets


class IntegrationSaveError(Exception):
    """Raised when settings cannot be saved."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def save_integration(
    connector_slug: str,
    settings: dict[str, Any],
    *,
    integration_id: uuid.UUID | None = None,
) -> tuple[Integration, dict[str, Any]]:
    """Save settings, then run the connector connection test."""

    if get_enabled(connector_slug) is None:
        raise IntegrationSaveError(404, "Connector not found")

    now = datetime.now(timezone.utc)
    session = get_session_factory()()
    try:
        if integration_id is None:
            integration = Integration(
                id=uuid.uuid4(),
                connector_slug=connector_slug,
                settings={},
                last_test=None,
                status="active",
                created_at=now,
                updated_at=now,
            )
            session.add(integration)
            session.flush()
        else:
            existing = session.get(Integration, integration_id)
            if existing is None:
                raise IntegrationSaveError(404, "Integration not found")
            integration = existing
            integration.connector_slug = connector_slug
            integration.updated_at = now

        integration.settings = store_form_secrets(
            session,
            integration.id,
            connector_slug,
            dict(settings),
        )
        session.commit()
    except DataError as exc:
        # Postgres refuses some JSON values, such as a NUL character in a string.
        session.rollback()
        raise IntegrationSaveError(422, "Settings contain a value that cannot be stored") from exc
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

    result = _test_and_store(integration)
    integration.last_test = result
    return integration, result


def test_saved_integration(integration_id: uuid.UUID) -> dict[str, Any]:
    """Run the connection test for a saved integration."""

    with get_session_factory()() as session:
        integration = session.get(Integration, integration_id)
    if integration is None:
        raise IntegrationSaveError(404, "Integration not found")
    return _test_and_store(integration)


def _test_and_store(integration: Integration) -> dict[str, Any]:
    """Test a detached integration and store the result.

    No database connection is held while the provider is called. ``updated_at`` marks the
    settings save, so a result for settings replaced in the meantime is not stored.
    """

    plain_settings = decrypt_integration_settings(
        integration.id,
        integration.settings,
        integration.connector_slug,
    )
    result = run_connection_test(integration.connector_slug, plain_settings)
    with get_session_factory().begin() as session:
        session.execute(
            update(Integration)
            .where(Integration.id == integration.id, Integration.updated_at == integration.updated_at)
            .values(last_test=result)
        )
    return result
