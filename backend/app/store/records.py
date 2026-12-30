"""Upsert, fetch, and soft-delete provider records."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, case, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.connectors.registry import get_enabled
from app.db import get_session_factory
from app.integrations.models import Integration
from app.store.models import Record, ResourceSchema
from app.store.tracking import note_added, note_deleted, note_seen, note_updated
from app.store.validation import validate_data
from app.webhooks.events import record_changes
from app.webhooks.models import RECORD_ADDED, RECORD_DELETED, RECORD_UPDATED


def upsert(
    integration_id: uuid.UUID | str,
    resource_type: str,
    external_id: str,
    data: dict[str, Any],
    *,
    schema_version: int | None = None,
    provider_updated_at: datetime | None = None,
    session: Session | None = None,
) -> dict[str, Any]:
    stored = upsert_many(
        integration_id,
        resource_type,
        [
            {
                "external_id": external_id,
                "data": data,
                "schema_version": schema_version,
                "provider_updated_at": provider_updated_at,
            }
        ],
        session=session,
    )
    return stored[0]


def upsert_many(
    integration_id: uuid.UUID | str,
    resource_type: str,
    items: list[dict[str, Any]],
    *,
    session: Session | None = None,
) -> list[dict[str, Any]]:
    integration_uuid = _as_uuid(integration_id)
    now = datetime.now(timezone.utc)
    results: list[dict[str, Any]] = []
    changes: list[tuple[str, str]] = []
    with _session_scope(session) as db:
        schema, default_version = _schema_for(db, integration_uuid, resource_type)
        for item in items:
            data = item["data"]
            if not isinstance(data, dict):
                raise ValueError("Record data must be an object")
            validate_data(schema, data)
            external_id = str(item["external_id"])
            previous = db.scalar(
                select(Record).where(
                    Record.integration_id == integration_uuid,
                    Record.resource_type == resource_type,
                    Record.external_id == external_id,
                )
            )
            previous_missing = previous is None
            previous_deleted = None if previous is None else previous.deleted_at
            previous_data = None if previous is None else dict(previous.data)
            version = item.get("schema_version") or default_version
            new_row = insert(Record).values(
                id=uuid.uuid4(),
                integration_id=integration_uuid,
                resource_type=resource_type,
                external_id=external_id,
                data=data,
                schema_version=version,
                provider_updated_at=item.get("provider_updated_at"),
                created_at=now,
                updated_at=now,
                deleted_at=None,
            )
            unchanged = and_(
                Record.data == new_row.excluded.data,
                Record.deleted_at.is_(None),
            )
            stmt = new_row.on_conflict_do_update(
                constraint="uq_records_integration_resource_external",
                set_={
                    "data": new_row.excluded.data,
                    "schema_version": new_row.excluded.schema_version,
                    "provider_updated_at": new_row.excluded.provider_updated_at,
                    "deleted_at": None,
                    "updated_at": case((unchanged, Record.updated_at), else_=now),
                },
            ).returning(Record)
            record = db.execute(stmt).scalar_one()
            db.refresh(record)
            note_seen(external_id)
            if previous_missing or previous_deleted is not None:
                note_added()
                changes.append((RECORD_ADDED, external_id))
            elif previous_data != data:
                note_updated()
                changes.append((RECORD_UPDATED, external_id))
            results.append(_record_dict(record))
        record_changes(db, integration_uuid, resource_type, changes, now)
    return results


def get(
    integration_id: uuid.UUID | str,
    resource_type: str,
    external_id: str,
) -> dict[str, Any] | None:
    with get_session_factory()() as session:
        record = session.scalar(
            select(Record).where(
                Record.integration_id == _as_uuid(integration_id),
                Record.resource_type == resource_type,
                Record.external_id == str(external_id),
            )
        )
        if record is None:
            return None
        return _record_dict(record)


def soft_delete(
    integration_id: uuid.UUID | str,
    resource_type: str,
    external_id: str,
    *,
    session: Session | None = None,
) -> dict[str, Any] | None:
    deleted = soft_delete_many(integration_id, resource_type, [external_id], session=session)
    return deleted[0] if deleted else None


def soft_delete_many(
    integration_id: uuid.UUID | str,
    resource_type: str,
    external_ids: list[str],
    *,
    session: Session | None = None,
) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    integration_uuid = _as_uuid(integration_id)
    ids = [str(external_id) for external_id in external_ids]
    with _session_scope(session) as db:
        live_ids = set(
            db.scalars(
                select(Record.external_id).where(
                    Record.integration_id == integration_uuid,
                    Record.resource_type == resource_type,
                    Record.external_id.in_(ids),
                    Record.deleted_at.is_(None),
                )
            ).all()
        )
        db.execute(
            update(Record)
            .where(
                Record.integration_id == integration_uuid,
                Record.resource_type == resource_type,
                Record.external_id.in_(ids),
                Record.deleted_at.is_(None),
            )
            .values(deleted_at=now, updated_at=now)
        )
        for _external_id in live_ids:
            note_deleted()
        deleted = [(RECORD_DELETED, external_id) for external_id in dict.fromkeys(ids) if external_id in live_ids]
        record_changes(db, integration_uuid, resource_type, deleted, now)
        records = db.scalars(
            select(Record).where(
                Record.integration_id == integration_uuid,
                Record.resource_type == resource_type,
                Record.external_id.in_(ids),
            )
        ).all()
        by_external_id = {record.external_id: _record_dict(record) for record in records}
    return [by_external_id[external_id] for external_id in ids if external_id in by_external_id]


def live_external_ids(
    integration_id: uuid.UUID | str,
    resource_type: str,
    *,
    session: Session | None = None,
) -> list[str]:
    integration_uuid = _as_uuid(integration_id)
    with _session_scope(session) as db:
        return list(
            db.scalars(
                select(Record.external_id).where(
                    Record.integration_id == integration_uuid,
                    Record.resource_type == resource_type,
                    Record.deleted_at.is_(None),
                )
            ).all()
        )


@contextmanager
def _session_scope(session: Session | None) -> Iterator[Session]:
    if session is not None:
        yield session
        return
    with get_session_factory().begin() as owned:
        yield owned


def _schema_for(session: Any, integration_id: uuid.UUID, resource_type: str) -> tuple[dict[str, Any], int]:
    integration = session.get(Integration, integration_id)
    if integration is None:
        raise ValueError("Integration not found")
    stored = session.scalar(
        select(ResourceSchema).where(
            ResourceSchema.connector_slug == integration.connector_slug,
            ResourceSchema.resource_type == resource_type,
        )
    )
    if stored is not None:
        return stored.json_schema, stored.schema_version

    connector = get_enabled(integration.connector_slug)
    if connector is None:
        raise ValueError(f"Connector {integration.connector_slug} is not enabled")
    for resource in connector.resource_types:
        if resource.name == resource_type:
            return resource.schema, resource.schema_version
    raise ValueError(f"Unknown resource type {resource_type}")


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _record_dict(record: Record) -> dict[str, Any]:
    return {
        "id": record.id,
        "integration_id": record.integration_id,
        "resource_type": record.resource_type,
        "external_id": record.external_id,
        "data": record.data,
        "schema_version": record.schema_version,
        "provider_updated_at": record.provider_updated_at,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "deleted_at": record.deleted_at,
    }
