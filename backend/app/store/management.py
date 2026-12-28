"""Management API so a signed-in session can browse an integration's stored records."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select

from app.auth.scopes import require_integration
from app.connectors.base import ResourceType
from app.connectors.registry import LoadedConnector, get_enabled
from app.db import get_session_factory
from app.errors import ApiError
from app.integrations.models import Integration
from app.integrations.store import get_integration
from app.logging import set_integration_id
from app.pagination import ListPage, PageParams, paginate_items
from app.store.models import Record
from app.store.query import get_record, list_records, parse_record_query, resource_for

router = APIRouter(prefix="/integrations")


def _integration_connector(integration_id: UUID) -> tuple[Integration, LoadedConnector]:
    integration = get_integration(integration_id)
    connector = get_enabled(integration.connector_slug)
    if connector is None:
        raise ApiError("connector_not_found")
    return integration, connector


def declared_fields(resource: ResourceType) -> list[str]:
    properties = resource.schema.get("properties")
    if isinstance(properties, dict) and properties:
        return [str(name) for name in properties]
    return [field.path for field in resource.filterable_fields]


def record_count(integration_id: UUID, resource_type: str) -> int:
    with get_session_factory()() as session:
        count = session.scalar(
            select(func.count())
            .select_from(Record)
            .where(
                Record.integration_id == integration_id,
                Record.resource_type == resource_type,
                Record.deleted_at.is_(None),
            )
        )
    return int(count or 0)


def serialize_resource(integration_id: UUID, resource: ResourceType) -> dict[str, Any]:
    return {
        "name": resource.name,
        "record_count": record_count(integration_id, resource.name),
        "searchable": bool(resource.searchable_fields),
        "fields": declared_fields(resource),
        "filterable_fields": [{"path": field.path, "type": field.type} for field in resource.filterable_fields],
    }


@router.get("/{integration_id}/resources", dependencies=[Depends(require_integration("read"))])
def list_integration_resources(integration_id: UUID, page: PageParams) -> ListPage:
    """Return this integration's resource types, with live record counts and declared fields."""

    set_integration_id(str(integration_id))
    _integration, connector = _integration_connector(integration_id)
    return paginate_items(
        connector.resource_types,
        page,
        key=lambda resource: (resource.name, resource.name),
        serialize=lambda resource: serialize_resource(integration_id, resource),
    )


@router.get("/{integration_id}/records/{resource}", dependencies=[Depends(require_integration("read"))])
def list_integration_records(
    integration_id: UUID,
    resource: str,
    request: Request,
    page: PageParams,
) -> ListPage:
    """List stored records of one resource. Filters, search, and paging match the connector path."""

    set_integration_id(str(integration_id))
    integration, _connector = _integration_connector(integration_id)
    declared = resource_for(integration.connector_slug, resource)
    query = parse_record_query(request.query_params, declared)
    return list_records(
        integration.id,
        integration.connector_slug,
        resource,
        query,
        page,
    )


@router.get(
    "/{integration_id}/records/{resource}/{external_id}",
    dependencies=[Depends(require_integration("read"))],
)
def read_integration_record(integration_id: UUID, resource: str, external_id: str) -> dict[str, Any]:
    """Return one stored record."""

    set_integration_id(str(integration_id))
    integration, _connector = _integration_connector(integration_id)
    return get_record(integration.id, integration.connector_slug, resource, external_id)
