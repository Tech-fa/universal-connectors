"""Persist integration settings and run the connector connection test."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from app.connectors.connection import run_connection_test
from app.connectors.registry import get_enabled
from app.db import get_session_factory
from app.integrations.models import Integration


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
    stored_settings = dict(settings)
    session = get_session_factory()()
    try:
        if integration_id is None:
            integration = Integration(
                id=uuid.uuid4(),
                connector_slug=connector_slug,
                settings=stored_settings,
                last_test=None,
                created_at=now,
                updated_at=now,
            )
            session.add(integration)
        else:
            integration = session.get(Integration, integration_id)
            if integration is None:
                raise IntegrationSaveError(404, "Integration not found")
            integration.connector_slug = connector_slug
            integration.settings = stored_settings
            integration.updated_at = now

        session.commit()
        session.refresh(integration)

        result = run_connection_test(integration.connector_slug, integration.settings)
        integration.last_test = result
        integration.updated_at = datetime.now(timezone.utc)
        session.commit()
        session.refresh(integration)
        session.expunge(integration)
        return integration, result
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def test_saved_integration(integration_id: uuid.UUID) -> dict[str, Any]:
    """Run the connection test for a saved integration."""

    session = get_session_factory()()
    try:
        integration = session.get(Integration, integration_id)
        if integration is None:
            raise IntegrationSaveError(404, "Integration not found")
        result = run_connection_test(integration.connector_slug, integration.settings)
        integration.last_test = result
        integration.updated_at = datetime.now(timezone.utc)
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
