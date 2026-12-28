"""Record store facade for connectors."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from app.pagination import ListPage, Page
from app.store import query, records
from app.store.query import Filter, RecordQuery, parse_record_query


def get(
    integration_id: UUID | str,
    resource_type: str,
    external_id: str,
) -> dict[str, Any] | None:
    return records.get(integration_id, resource_type, external_id)


def upsert(
    integration_id: UUID | str,
    resource_type: str,
    external_id: str,
    data: dict[str, Any],
    *,
    schema_version: int | None = None,
    provider_updated_at: datetime | None = None,
    session: Any = None,
) -> dict[str, Any]:
    return records.upsert(
        integration_id,
        resource_type,
        external_id,
        data,
        schema_version=schema_version,
        provider_updated_at=provider_updated_at,
        session=session,
    )


def upsert_many(
    integration_id: UUID | str,
    resource_type: str,
    items: list[dict[str, Any]],
    *,
    session: Any = None,
) -> list[dict[str, Any]]:
    return records.upsert_many(integration_id, resource_type, items, session=session)


def soft_delete(
    integration_id: UUID | str,
    resource_type: str,
    external_id: str,
    *,
    session: Any = None,
) -> dict[str, Any] | None:
    return records.soft_delete(integration_id, resource_type, external_id, session=session)


def soft_delete_many(
    integration_id: UUID | str,
    resource_type: str,
    external_ids: list[str],
    *,
    session: Any = None,
) -> list[dict[str, Any]]:
    return records.soft_delete_many(integration_id, resource_type, external_ids, session=session)


def list_records(
    integration_id: UUID | str,
    connector_slug: str,
    resource_type: str,
    query_params: RecordQuery,
    page: Page,
) -> ListPage:
    """Filter, sort, search, and page stored records. Connectors use this for their own reads."""

    return query.list_records(integration_id, connector_slug, resource_type, query_params, page)


def get_record(
    integration_id: UUID | str,
    connector_slug: str,
    resource_type: str,
    external_id: str,
) -> dict[str, Any]:
    return query.get_record(integration_id, connector_slug, resource_type, external_id)


__all__ = [
    "Filter",
    "RecordQuery",
    "get",
    "get_record",
    "list_records",
    "parse_record_query",
    "soft_delete",
    "soft_delete_many",
    "upsert",
    "upsert_many",
]
