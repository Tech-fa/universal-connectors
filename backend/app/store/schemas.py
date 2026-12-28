"""Persist connector resource declarations and keep filter indexes in sync."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text

from app.connectors.base import FilterableField, ResourceType
from app.connectors.registry import enabled_connectors
from app.db import get_engine, get_session_factory
from app.store.models import ResourceSchema
from app.store.paths import (
    INDEX_PREFIX,
    field_expression,
    index_name,
    require_resource_name,
    search_document_expression,
    search_index_name,
)
from app.store.validation import check_schema

INDEX_NAME = re.compile(rf"^{INDEX_PREFIX}[0-9a-f]+$")


def sync_resource_schemas() -> None:
    """Store declarations from enabled connectors and align filter indexes."""

    declared = _declared_resources()
    _store_declarations(declared)
    _sync_indexes(declared)


def _declared_resources() -> list[tuple[str, ResourceType]]:
    declared: list[tuple[str, ResourceType]] = []
    for connector in enabled_connectors():
        for resource in connector.resource_types:
            check_schema(resource.schema)
            require_resource_name(resource.name)
            declared.append((connector.slug, resource))
    return declared


def _store_declarations(declared: list[tuple[str, ResourceType]]) -> None:
    now = datetime.now(timezone.utc)
    wanted = {(slug, resource.name) for slug, resource in declared}
    with get_session_factory().begin() as session:
        existing = {
            (row.connector_slug, row.resource_type): row
            for row in session.scalars(select(ResourceSchema)).all()
        }
        for slug, resource in declared:
            fields = [_field_dict(field) for field in resource.filterable_fields]
            row = existing.get((slug, resource.name))
            if row is None:
                session.add(
                    ResourceSchema(
                        id=uuid.uuid4(),
                        connector_slug=slug,
                        resource_type=resource.name,
                        json_schema=resource.schema,
                        filterable_fields=fields,
                        schema_version=resource.schema_version,
                        created_at=now,
                        updated_at=now,
                    )
                )
                continue
            if (
                row.json_schema != resource.schema
                or row.filterable_fields != fields
                or row.schema_version != resource.schema_version
            ):
                row.json_schema = resource.schema
                row.filterable_fields = fields
                row.schema_version = resource.schema_version
                row.updated_at = now
        for key, row in existing.items():
            if key not in wanted:
                session.delete(row)


def _sync_indexes(declared: list[tuple[str, ResourceType]]) -> None:
    wanted: dict[str, str] = {}
    for slug, resource in declared:
        for field in resource.filterable_fields:
            name = index_name(slug, resource.name, field.path)
            wanted[name] = _create_sql(name, resource.name, field)
        if resource.searchable_fields:
            name = search_index_name(slug, resource.name, resource.searchable_fields)
            wanted[name] = _create_search_sql(name, resource.name, resource.searchable_fields)

    existing = _existing_indexes()
    for name, (valid, definition) in existing.items():
        expected = wanted.get(name)
        if expected is None or not valid or not _definition_matches(definition, expected):
            _drop_index(name)

    existing = _existing_indexes()
    for name, sql in wanted.items():
        current = existing.get(name)
        if current is not None and current[0]:
            continue
        _execute_concurrent(sql)


def _create_sql(name: str, resource: str, field: FilterableField) -> str:
    expression = field_expression(field.path, field.type)
    resource_name = require_resource_name(resource)
    using = "USING gin " if field.type == "string list" else ""
    return (
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON records {using}"
        f"({expression}) WHERE resource_type = '{resource_name}'"
    )


def _create_search_sql(name: str, resource: str, paths: tuple[str, ...]) -> str:
    expression = search_document_expression(paths)
    resource_name = require_resource_name(resource)
    return (
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON records USING gin "
        f"({expression}) WHERE resource_type = '{resource_name}'"
    )


def _definition_matches(definition: str, create_sql: str) -> bool:
    lowered = definition.lower()
    create_lowered = create_sql.lower()
    if "to_tsvector" in create_lowered or "to_tsvector" in lowered:
        return "to_tsvector" in lowered and "to_tsvector" in create_lowered and "simple" in lowered
    wants_gin = "using gin" in create_lowered
    has_gin = "using gin" in lowered
    if wants_gin or has_gin:
        return wants_gin and has_gin
    wants_numeric = "::numeric" in create_sql
    wants_boolean = "::boolean" in create_sql
    wants_datetime = "uc_immutable_timestamptz" in create_sql
    has_numeric = "numeric" in lowered
    has_boolean = "boolean" in lowered
    has_datetime = "uc_immutable_timestamptz" in lowered
    if wants_numeric:
        return has_numeric
    if wants_boolean:
        return has_boolean
    if wants_datetime:
        return has_datetime
    return not has_numeric and not has_boolean and not has_datetime


def _existing_indexes() -> dict[str, tuple[bool, str]]:
    sql = text(
        """
        SELECT idx.relname, indisvalid, pg_get_indexdef(i.indexrelid)
        FROM pg_index i
        JOIN pg_class idx ON idx.oid = i.indexrelid
        JOIN pg_class tbl ON tbl.oid = i.indrelid
        WHERE tbl.relname = 'records'
        """
    )
    with get_engine().connect() as connection:
        rows = connection.execute(sql).all()
    return {
        name: (bool(valid), definition)
        for name, valid, definition in rows
        if name.startswith(INDEX_PREFIX)
    }


def _drop_index(name: str) -> None:
    if INDEX_NAME.fullmatch(name) is None:
        raise ValueError(f"Refusing to drop unexpected index {name}")
    _execute_concurrent(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")


def _execute_concurrent(sql: str) -> None:
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text(sql))


def _field_dict(field: FilterableField) -> dict[str, Any]:
    return {"path": field.path, "type": field.type}
