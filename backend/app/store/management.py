"""Management API so a signed-in session can browse an integration's stored records."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.auth.scopes import IntegrationId, require_integration
from app.connectors.base import ResourceType
from app.connectors.registry import LoadedConnector, get_enabled
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.errors import ApiError
from app.integrations.models import Integration
from app.integrations.store import get_integration
from app.logging import set_integration_id
from app.pagination import ListPage, PageOf, PageParams, paginate_items
from app.store.models import Record
from app.store.query import get_record, list_records, parse_record_query, resource_for
from app.store.routes import ExternalId, RecordOut, ResourceName

router = APIRouter(prefix="/integrations", tags=["Integrations"])

INTEGRATION_NOT_FOUND = "No integration has this id."
CONNECTOR_NOT_FOUND = "The connector of this integration is not enabled any more."


class FilterableFieldOut(BaseModel):
    path: str = Field(description="The name to use as a filter and in `sort`.", examples=["subject"])
    type: Literal["string", "number", "boolean", "datetime", "string list"] = Field(
        description="The type of the field. It decides which filter operators work.", examples=["string"]
    )


class ResourceOut(BaseModel):
    """One kind of record that the connector declares."""

    name: str = Field(description="The name to use as `{resource}` in the record paths.", examples=["message"])
    record_count: int = Field(
        description="How many records are stored now, without the deleted ones.", ge=0, examples=[42]
    )
    searchable: bool = Field(description="Whether the record list accepts `q` for this resource.", examples=[True])
    fields: list[str] = Field(
        description="The names of the declared keys in `data` of a record.", examples=[["id", "subject"]]
    )
    filterable_fields: list[FilterableFieldOut] = Field(description="The fields that the record list can filter by.")


def integration_and_connector(integration_id: UUID) -> tuple[Integration, LoadedConnector]:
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


@router.get(
    "/{integration_id}/resources",
    dependencies=[Depends(require_integration("read"))],
    **endpoint_docs(
        summary="List resource types",
        what="Returns the kinds of record that the connector of this integration declares, by name, with how many"
        " are stored and which fields can be read and filtered.",
        when="Use it before you list records, to learn the values for `{resource}`, the filters and whether `q` works.",
        side_effects="None. It only reads what is stored here.",
        errors={"integration_not_found": INTEGRATION_NOT_FOUND, "connector_not_found": CONNECTOR_NOT_FOUND},
        response=PageOf[ResourceOut],
    ),
)
def list_integration_resources(integration_id: IntegrationId, page: PageParams) -> ListPage:
    """Return this integration's resource types, with live record counts and declared fields."""

    set_integration_id(str(integration_id))
    _integration, connector = integration_and_connector(integration_id)
    return paginate_items(
        connector.resource_types,
        page,
        key=lambda resource: (resource.name, resource.name),
        serialize=lambda resource: serialize_resource(integration_id, resource),
    )


@router.get(
    "/{integration_id}/records/{resource}",
    dependencies=[Depends(require_integration("read"))],
    **endpoint_docs(
        summary="List stored records of an integration",
        what="Returns the records of one resource that were copied from the provider, newest change first. Filter"
        " by any declared field, search with `q`, and choose the order with `sort`. The answer is the same as that of"
        " `GET /{slug}-integration/{integration_id}/records/{resource}`.",
        when="Use it with a web session, for a connector you do not know beforehand, or when the integration is"
        " paused, disconnected or in error: the connector path refuses the first two. The provider is not called, so"
        " the answer is as fresh as the last sync (`last_sync_at` of the integration).",
        side_effects="None. It only reads what is stored here.",
        errors={
            "integration_not_found": INTEGRATION_NOT_FOUND,
            "connector_not_found": CONNECTOR_NOT_FOUND,
            "not_found": "The connector has no resource with this name.",
            "invalid_request": "A filter, `sort` or `fields` names an unknown field, an operator does not fit the"
            " field, or a value has the wrong form. For an unknown field, `details.allowed_fields` lists the known"
            " ones.",
        },
        response=PageOf[RecordOut],
    ),
)
def list_integration_records(
    integration_id: IntegrationId,
    resource: ResourceName,
    request: Request,
    page: PageParams,
) -> ListPage:
    """List stored records of one resource. Filters, search, and paging match the connector path."""

    set_integration_id(str(integration_id))
    integration, _connector = integration_and_connector(integration_id)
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
    "/{integration_id}/records/{resource}/{external_id:path}",
    dependencies=[Depends(require_integration("read"))],
    **endpoint_docs(
        summary="Read one stored record of an integration",
        what="Returns one record by the id the provider gave it.",
        when="Use it when you know the `external_id`, with a web session, or when the integration is paused,"
        " disconnected or in error. The provider is not called, so the answer is as fresh as the last sync.",
        side_effects="None. It only reads what is stored here.",
        errors={
            "integration_not_found": INTEGRATION_NOT_FOUND,
            "connector_not_found": CONNECTOR_NOT_FOUND,
            "not_found": "The connector has no resource with this name, or no record has this id, or it was deleted"
            " at the provider.",
        },
        response=RecordOut,
    ),
)
def read_integration_record(
    integration_id: IntegrationId, resource: ResourceName, external_id: ExternalId
) -> dict[str, Any]:
    """Return one stored record."""

    set_integration_id(str(integration_id))
    integration, _connector = integration_and_connector(integration_id)
    return get_record(integration.id, integration.connector_slug, resource, external_id)
