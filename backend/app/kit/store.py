"""Record store facade for connectors."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from app.store import records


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
) -> dict[str, Any]:
    return records.upsert(
        integration_id,
        resource_type,
        external_id,
        data,
        schema_version=schema_version,
        provider_updated_at=provider_updated_at,
    )


def upsert_many(
    integration_id: UUID | str,
    resource_type: str,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return records.upsert_many(integration_id, resource_type, items)


def soft_delete(
    integration_id: UUID | str,
    resource_type: str,
    external_id: str,
) -> dict[str, Any] | None:
    return records.soft_delete(integration_id, resource_type, external_id)


def soft_delete_many(
    integration_id: UUID | str,
    resource_type: str,
    external_ids: list[str],
) -> list[dict[str, Any]]:
    return records.soft_delete_many(integration_id, resource_type, external_ids)
