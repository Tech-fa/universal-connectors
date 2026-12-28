"""Mount enabled connector routers and guard each integration call."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, Path
from starlette.requests import Request
from starlette.routing import BaseRoute

from app.auth.scopes import CONNECTOR_SCOPE, check_integration, declare_scope, require_connector
from app.connectors.registry import enabled_connectors
from app.db import get_session_factory
from app.errors import ApiError
from app.integrations.models import Integration
from app.kit.context import ConnectorIntegration, ProviderClient, set_vault_integration
from app.logging import set_integration_id
from app.store.routes import router as records_router
from app.vault import decrypt_integration_settings

MOUNT_MARK = "connector_mount"
BLOCKED_STATUSES = {
    "draft": "integration_not_ready",
    "connecting": "integration_not_ready",
    "paused": "integration_paused",
    "disconnected": "integration_disconnected",
    "deleting": "integration_deleting",
}


def mount_connector_routers(app: FastAPI) -> None:
    """Serve each enabled connector at ``/{slug}-integration/{integration_id}/``."""

    unmount_connector_routers(app)
    # Connector routers add no lifespan of their own. Keep the app lifespan
    # so a later remount does not nest another wrap around startup.
    lifespan_context = app.router.lifespan_context
    insert_at = _fallback_index(app)
    mounted: list[BaseRoute] = []
    for connector in enabled_connectors():
        before = len(app.router.routes)
        prefix = f"/{connector.slug}-integration/{{integration_id}}"
        dependencies = [Depends(_guard_for(connector.slug)), Depends(_bind_vault)]
        app.include_router(
            records_router,
            prefix=prefix,
            dependencies=dependencies,
            tags=[connector.name],
        )
        app.include_router(
            connector.router,
            prefix=prefix,
            dependencies=dependencies,
            tags=[connector.name],
        )
        added = list(app.router.routes[before:])
        del app.router.routes[before:]
        for route in added:
            setattr(route, MOUNT_MARK, True)
        mounted.extend(added)
    for offset, route in enumerate(mounted):
        app.router.routes.insert(insert_at + offset, route)
    app.router.lifespan_context = lifespan_context
    app.openapi_schema = None  # the API description lists the routes that are mounted now


def unmount_connector_routers(app: FastAPI) -> None:
    app.router.routes[:] = [
        route for route in app.router.routes if not getattr(route, MOUNT_MARK, False)
    ]


def decrypt_settings(
    stored: dict[str, Any] | None,
    *,
    integration_id: Any | None = None,
    connector_slug: str | None = None,
) -> dict[str, Any]:
    """Return integration settings with secret form fields decrypted."""

    if integration_id is None:
        return dict(stored or {})
    return decrypt_integration_settings(integration_id, stored, connector_slug)


def _fallback_index(app: FastAPI) -> int:
    for index, route in enumerate(app.router.routes):
        if getattr(route, "name", None) == "connector_endpoint":
            return index
    return len(app.router.routes)


# Text, not a UUID: a value that is not an id is answered with integration_not_found.
IntegrationPathId = Annotated[
    str,
    Path(
        description="The `id` of an integration of this connector, from `GET /api/integrations`.",
        examples=["7c9e6679-7425-40de-944b-e07fc1f90ae7"],
        json_schema_extra={"format": "uuid"},
    ),
]


def load_covered_integration(request: Request, slug: str, integration_id: str) -> Integration:
    """Return the integration in a connector path. Raise when it is not there or the caller does not reach it."""

    require_connector(request, slug)
    parsed_id = _parse_integration_id(integration_id)
    if parsed_id is None:
        raise ApiError("integration_not_found")
    set_integration_id(str(parsed_id))
    integration = _load_integration(parsed_id)
    if integration is None or integration.connector_slug != slug:
        raise ApiError("integration_not_found")
    check_integration(request, parsed_id)
    return integration


def _guard_for(slug: str) -> Callable[[Request, str], None]:
    def guard(request: Request, integration_id: IntegrationPathId) -> None:
        covered = load_covered_integration(request, slug, integration_id)
        blocked = BLOCKED_STATUSES.get(covered.status)
        if blocked is not None:
            raise ApiError(blocked)
        from app.oauth import ensure_fresh_token

        ensure_fresh_token(covered.id)
        integration = _load_integration(covered.id)
        if integration is None or integration.connector_slug != slug:
            raise ApiError("integration_not_found")
        blocked = BLOCKED_STATUSES.get(integration.status)
        if blocked is not None:
            raise ApiError(blocked)
        request.state.connector_integration = ConnectorIntegration(
            id=integration.id,
            connector_slug=integration.connector_slug,
            status=integration.status,
        )
        request.state.connector_settings = decrypt_settings(
            integration.settings,
            integration_id=integration.id,
            connector_slug=integration.connector_slug,
        )
        request.state.provider_client = ProviderClient(integration_id=integration.id)

    return declare_scope(guard, CONNECTOR_SCOPE)


async def _bind_vault(request: Request) -> None:
    """Bind ``kit.vault`` to the guarded integration.

    This must stay async: a sync dependency runs in a worker thread with a copy of the
    context, so the handler would not see the binding.
    """

    set_vault_integration(request.state.connector_integration.id)


def _parse_integration_id(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _load_integration(integration_id: UUID) -> Integration | None:
    with get_session_factory()() as session:
        return session.get(Integration, integration_id)
