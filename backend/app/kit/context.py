"""Per-request integration context handed to connector route handlers."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from starlette.requests import Request

_vault_integration_id: ContextVar[UUID | None] = ContextVar(
    "vault_integration_id",
    default=None,
)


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


def set_vault_integration(integration_id: UUID | None) -> None:
    _vault_integration_id.set(integration_id)


def get_vault_integration() -> UUID:
    integration_id = _vault_integration_id.get()
    if integration_id is None:
        from app.vault import VaultError

        raise VaultError("No integration is bound to the vault")
    return integration_id
