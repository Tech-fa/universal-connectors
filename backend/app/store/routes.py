"""List and read stored records for every declared connector resource."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from app.pagination import ListPage, PageParams
from app.store.query import get_record, list_records, parse_record_query, resource_for

router = APIRouter()


@router.get("/records/{resource}")
def list_stored_records(
    resource: str,
    request: Request,
    page: PageParams,
) -> ListPage:
    integration = request.state.connector_integration
    declared = resource_for(integration.connector_slug, resource)
    query = parse_record_query(request.query_params, declared)
    return list_records(
        integration.id,
        integration.connector_slug,
        resource,
        query,
        page,
    )


@router.get("/records/{resource}/{external_id}")
def read_stored_record(resource: str, external_id: str, request: Request) -> dict[str, Any]:
    integration = request.state.connector_integration
    return get_record(
        integration.id,
        integration.connector_slug,
        resource,
        external_id,
    )
