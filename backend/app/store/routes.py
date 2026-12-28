"""List and read stored records for every declared connector resource."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, Field

from app.endpoint_docs import endpoint_docs
from app.pagination import ListPage, PageOf, PageParams
from app.store.query import get_record, list_records, parse_record_query, resource_for

router = APIRouter()

ResourceName = Annotated[
    str, Path(description="The kind of record. Each connector declares its own.", examples=["message"])
]
ExternalId = Annotated[
    str,
    Path(
        description="The id the provider gave the item: `external_id` of a record. A `/` in the id is sent as `%2F`.",
        examples=["m-1"],
    ),
]


class RecordOut(BaseModel):
    """One stored record. ``app.openapi`` puts the connector's own schema in ``data``."""

    id: UUID = Field(description="The id of the stored record.", examples=["2d1f0e9c-8b7a-4650-9f3e-2d1c0b9a8f7e"])
    integration_id: UUID = Field(
        description="The integration the record belongs to.", examples=["7c9e6679-7425-40de-944b-e07fc1f90ae7"]
    )
    resource_type: str = Field(description="The kind of record.", examples=["message"])
    external_id: str = Field(
        description="The id of the item at the provider. Use it to read this record again.", examples=["m-1"]
    )
    schema_version: int = Field(description="The version of the schema that `data` was stored with.", examples=[1])
    provider_updated_at: datetime | None = Field(
        description="When the provider last changed the item. Null when the provider does not say.",
        examples=["2026-01-02T03:04:05+00:00"],
    )
    created_at: datetime = Field(
        description="When the record was first stored here.", examples=["2026-01-02T03:05:00+00:00"]
    )
    updated_at: datetime = Field(
        description="When the stored record last changed. `changed_since` compares with this.",
        examples=["2026-01-02T03:05:00+00:00"],
    )
    deleted_at: datetime | None = Field(
        description="When the item was found deleted at the provider. Null while it exists.",
        examples=[None, "2026-02-01T00:00:00+00:00"],
    )
    data: dict[str, Any] | None = Field(
        description="The item itself. Null for a deleted record in a list with `changed_since`. With `fields`, only"
        " the named keys.",
        examples=[{"id": "m-1", "subject": "Invoice 42"}],
    )


@router.get(
    "/records/{resource}",
    **endpoint_docs(
        summary="List stored records",
        what="Returns the records of one resource that were copied from the provider, newest change first. Filter"
        " by any declared field, search with `q`, and choose the order with `sort`.",
        when="Use it to find items, or to follow changes: send `changed_since` with the time of your last call and"
        " read every page. The provider is not called, so the answer is as fresh as the last sync"
        " (`last_sync_at` of the integration).",
        side_effects="None. It only reads what is stored here.",
        errors={
            "not_found": "The connector has no resource with this name.",
            "invalid_request": "A filter, `sort` or `fields` names an unknown field, an operator does not fit the"
            " field, or a value has the wrong form. For an unknown field, `details.allowed_fields` lists the known"
            " ones.",
        },
        response=PageOf[RecordOut],
    ),
)
def list_stored_records(
    resource: ResourceName,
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


@router.get(
    "/records/{resource}/{external_id:path}",
    **endpoint_docs(
        summary="Read one stored record",
        what="Returns one record by the id the provider gave it.",
        when="Use it when you know the `external_id`. The provider is not called, so the answer is as fresh as the"
        " last sync.",
        side_effects="None. It only reads what is stored here.",
        errors={
            "not_found": "The connector has no resource with this name, or no record has this id, or it was deleted"
            " at the provider."
        },
        response=RecordOut,
    ),
)
def read_stored_record(resource: ResourceName, external_id: ExternalId, request: Request) -> dict[str, Any]:
    integration = request.state.connector_integration
    return get_record(
        integration.id,
        integration.connector_slug,
        resource,
        external_id,
    )
