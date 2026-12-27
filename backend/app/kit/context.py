"""Per-request integration context handed to connector route handlers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from starlette.requests import Request


@dataclass(frozen=True)
class ConnectorIntegration:
    """Saved integration a connector handler is allowed to use."""

    id: UUID
    connector_slug: str
    status: str


@dataclass(frozen=True)
class ProviderClient:
    """Authorized provider client. Until a real client exists, this stub holds the integration id."""

    integration_id: UUID


def get_connector_integration(request: Request) -> ConnectorIntegration:
    integration: ConnectorIntegration = request.state.connector_integration
    return integration


def get_connector_settings(request: Request) -> dict[str, Any]:
    settings: dict[str, Any] = request.state.connector_settings
    return settings


def get_provider_client(request: Request) -> ProviderClient:
    client: ProviderClient = request.state.provider_client
    return client
