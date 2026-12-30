"""Filter, sort, search, and page stored records."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import Select, and_, literal_column, or_, select, text
from sqlalchemy.orm import Session
from starlette.datastructures import QueryParams

from app.connectors.base import ResourceType
from app.connectors.registry import get_enabled
from app.db import get_session_factory
from app.errors import ApiError
from app.pagination import ListPage, Page, decode_cursor, encode_cursor
from app.store.models import Record
from app.store.paths import field_expression, search_document_expression

RESERVED_PARAMS = frozenset(
    {"limit", "cursor", "sort", "fields", "changed_since", "include_deleted", "q"}
)
FILTER_KEY = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_.]*)(?:\[(eq|in|gt|gte|lt|lte|contains)\])?$"
)
OPERATORS_FOR_TYPE = {
    "string": frozenset({"eq", "in", "gt", "gte", "lt", "lte", "contains"}),
    "number": frozenset({"eq", "in", "gt", "gte", "lt", "lte"}),
    "boolean": frozenset({"eq", "in"}),
    "datetime": frozenset({"eq", "in", "gt", "gte", "lt", "lte"}),
    "string list": frozenset({"contains"}),
}
MAX_EXPONENT = 1000
TRUE_VALUES = frozenset({"true", "1", "yes"})
FALSE_VALUES = frozenset({"false", "0", "no"})


@dataclass(frozen=True)
class Filter:
    path: str
    operator: str
    value: str


@dataclass(frozen=True)
class RecordQuery:
    filters: tuple[Filter, ...] = ()
    sort: str | None = None
    fields: tuple[str, ...] | None = None
    changed_since: datetime | None = None
    include_deleted: bool = False
    q: str | None = None


def resource_for(connector_slug: str, resource_type: str) -> ResourceType:
    connector = get_enabled(connector_slug)
    if connector is None:
        raise ApiError("connector_not_found")
    for resource in connector.resource_types:
        if resource.name == resource_type:
            return resource
    raise ApiError("not_found", f"Unknown resource {resource_type}.")


def parse_record_query(params: QueryParams, resource: ResourceType) -> RecordQuery:
    allowed = _allowed_fields(resource)
    filters: list[Filter] = []
    sort = params.get("sort")
    fields_raw = params.get("fields")
    changed_raw = params.get("changed_since")
    include_raw = params.get("include_deleted")
    q = params.get("q")

    for key, value in params.multi_items():
        if key in RESERVED_PARAMS:
            continue
        match = FILTER_KEY.fullmatch(key)
        if match is None:
            raise ApiError("invalid_request", f"Unknown query parameter {key}.")
        path, operator = match.group(1), match.group(2) or "eq"
        field = allowed.get(path)
        if field is None:
            raise _unknown_field(path, allowed)
        if operator not in OPERATORS_FOR_TYPE[field]:
            raise ApiError(
                "invalid_request",
                f"Operator {operator} is not allowed on {path}.",
            )
        filters.append(Filter(path, operator, value))

    fields = None
    if fields_raw is not None:
        chosen = tuple(part.strip() for part in fields_raw.split(",") if part.strip())
        if not chosen:
            raise ApiError("invalid_request", "fields must name at least one field.")
        properties = _schema_properties(resource)
        unknown = [name for name in chosen if name not in properties]
        if unknown:
            raise ApiError(
                "invalid_request",
                f"Unknown field {unknown[0]}.",
                details={"allowed_fields": sorted(properties)},
            )
        fields = chosen

    changed_since = None
    if changed_raw is not None:
        changed_since = _parse_datetime(changed_raw, "changed_since")

    include_deleted = False
    if include_raw is not None:
        include_deleted = _parse_bool(include_raw, "include_deleted")

    if q is not None:
        if not resource.searchable_fields:
            raise ApiError(
                "invalid_request",
                "This resource has no searchable field.",
            )
        if not q.strip():
            raise ApiError("invalid_request", "q must not be empty.")

    if sort is not None:
        sort_path = sort[1:] if sort.startswith("-") else sort
        if sort_path not in allowed and sort_path not in {"updated_at", "created_at", "id"}:
            raise _unknown_field(sort_path, allowed)
        _refuse_string_list_sort(sort_path, allowed)

    return RecordQuery(
        filters=tuple(filters),
        sort=sort,
        fields=fields,
        changed_since=changed_since,
        include_deleted=include_deleted,
        q=q,
    )


def list_records(
    integration_id: uuid.UUID | str,
    connector_slug: str,
    resource_type: str,
    query: RecordQuery,
    page: Page,
) -> ListPage:
    resource = resource_for(connector_slug, resource_type)
    _check_query(resource, query)
    statement = _filtered_select(integration_id, resource, query)
    sort_sql, descending, sort_type = _sort_plan(resource, query)
    with get_session_factory()() as session:
        return _page(session, statement, page, sort_sql, descending, sort_type, query, resource)


def get_record(
    integration_id: uuid.UUID | str,
    connector_slug: str,
    resource_type: str,
    external_id: str,
    *,
    fields: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    resource = resource_for(connector_slug, resource_type)
    with get_session_factory()() as session:
        record = session.scalar(
            select(Record).where(
                Record.integration_id == _as_uuid(integration_id),
                Record.resource_type == resource.name,
                Record.external_id == str(external_id),
                Record.deleted_at.is_(None),
            )
        )
    if record is None:
        raise ApiError("not_found")
    return serialize_record(record, fields=fields)


def serialize_record(
    record: Record,
    *,
    fields: tuple[str, ...] | None = None,
    hide_deleted_data: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": str(record.id),
        "integration_id": str(record.integration_id),
        "resource_type": record.resource_type,
        "external_id": record.external_id,
        "schema_version": record.schema_version,
        "provider_updated_at": _iso(record.provider_updated_at),
        "created_at": _iso(record.created_at),
        "updated_at": _iso(record.updated_at),
        "deleted_at": _iso(record.deleted_at),
    }
    if hide_deleted_data and record.deleted_at is not None:
        payload["data"] = None
        return payload
    data = dict(record.data)
    if fields is not None:
        data = {name: data[name] for name in fields if name in data}
    payload["data"] = data
    return payload


def _filtered_select(
    integration_id: uuid.UUID | str,
    resource: ResourceType,
    query: RecordQuery,
) -> Select[Any]:
    statement = select(Record).where(
        Record.integration_id == _as_uuid(integration_id),
        Record.resource_type == resource.name,
    )
    if query.changed_since is None and not query.include_deleted:
        statement = statement.where(Record.deleted_at.is_(None))
    if query.changed_since is not None:
        statement = statement.where(Record.updated_at >= query.changed_since)
    allowed = _allowed_fields(resource)
    for item in query.filters:
        statement = statement.where(_filter_clause(item, allowed[item.path]))
    if query.q is not None:
        statement = statement.where(
            text(
                f"{search_document_expression(resource.searchable_fields)} "
                "@@ plainto_tsquery('simple', :search_q)"
            ).bindparams(search_q=query.q)
        )
    return statement


def _filter_clause(item: Filter, field_type: str) -> Any:
    expression: Any = literal_column(field_expression(item.path, field_type))
    if item.operator == "in":
        values = [_coerce(part, field_type, item.path) for part in item.value.split(",")]
        if not values or any(value is None for value in values):
            raise ApiError("invalid_request", f"{item.path}[in] needs at least one value.")
        return expression.in_(values)
    if item.operator == "contains":
        if field_type == "string list":
            encoded = json.dumps([item.value])
            return text(
                f"({field_expression(item.path, field_type)} @> CAST(:contains_list AS jsonb))"
            ).bindparams(contains_list=encoded)
        escaped = item.value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return expression.ilike(f"%{escaped}%", escape="\\")
    value = _coerce(item.value, field_type, item.path)
    if item.operator == "eq":
        return expression == value
    if item.operator == "gt":
        return expression > value
    if item.operator == "gte":
        return expression >= value
    if item.operator == "lt":
        return expression < value
    return expression <= value


def _sort_plan(resource: ResourceType, query: RecordQuery) -> tuple[Any, bool, type]:
    if query.changed_since is not None and query.sort is None:
        return Record.updated_at, False, datetime
    sort = query.sort or "-updated_at"
    descending = sort.startswith("-")
    path = sort[1:] if descending else sort
    if path == "updated_at":
        return Record.updated_at, descending, datetime
    if path == "created_at":
        return Record.created_at, descending, datetime
    if path == "id":
        return Record.id, descending, uuid.UUID
    field_type = _allowed_fields(resource)[path]
    python_type = {
        "string": str,
        "number": Decimal,
        "boolean": bool,
        "datetime": datetime,
        "string list": str,
    }[field_type]
    return literal_column(field_expression(path, field_type)), descending, python_type


def _page(
    session: Session,
    statement: Select[Any],
    page: Page,
    sort_sql: Any,
    descending: bool,
    sort_type: type,
    query: RecordQuery,
    resource: ResourceType,
) -> ListPage:
    if page.cursor is not None:
        value, last_id = _decode_record_cursor(page.cursor, sort_type)
        statement = statement.where(_after_cursor(sort_sql, value, last_id, descending))
    order = (
        (sort_sql.desc().nulls_first(), Record.id.desc())
        if descending
        else (sort_sql.asc().nulls_last(), Record.id.asc())
    )
    rows = list(session.scalars(statement.order_by(*order).limit(page.limit + 1)))
    shown = rows[: page.limit]
    hide_deleted = query.changed_since is not None
    items = [
        serialize_record(row, fields=query.fields, hide_deleted_data=hide_deleted) for row in shown
    ]
    next_cursor = None
    if len(rows) > page.limit and shown:
        last_row = shown[-1]
        next_cursor = encode_cursor(_cursor_value(last_row, sort_sql, resource, query), last_row.id)
    return {"items": items, "next_cursor": next_cursor}


def _cursor_value(record: Record, sort_sql: Any, resource: ResourceType, query: RecordQuery) -> Any:
    if query.changed_since is not None and query.sort is None:
        return record.updated_at
    sort = query.sort or "-updated_at"
    path = sort[1:] if sort.startswith("-") else sort
    if path == "updated_at":
        return record.updated_at
    if path == "created_at":
        return record.created_at
    if path == "id":
        return str(record.id)
    value = _read_path(record.data, path)
    field_type = _allowed_fields(resource)[path]
    if value is None:
        return None
    if field_type == "number":
        return str(value)
    if field_type == "datetime":
        return value
    if field_type == "boolean":
        return bool(value)
    if field_type == "string list":
        return json.dumps(value)
    return str(value)


def _after_cursor(sort_sql: Any, last_value: Any, last_id: uuid.UUID, descending: bool) -> Any:
    """Keyset predicate that keeps rows whose sort field is missing.

    Ascending order puts those rows last; descending order puts them first.
    """

    id_after = Record.id < last_id if descending else Record.id > last_id
    if last_value is None:
        same_null = and_(sort_sql.is_(None), id_after)
        if descending:
            return or_(same_null, sort_sql.is_not(None))
        return same_null
    value_after = sort_sql < last_value if descending else sort_sql > last_value
    same_value = and_(sort_sql == last_value, id_after)
    if descending:
        return or_(value_after, same_value)
    return or_(value_after, same_value, sort_sql.is_(None))


def _decode_record_cursor(cursor: str, sort_type: type) -> tuple[Any, uuid.UUID]:
    import base64

    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value, item_id = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        restored_id = uuid.UUID(str(item_id))
        if value is None:
            return None, restored_id
        if sort_type is datetime or sort_type is uuid.UUID:
            restored, _ = decode_cursor(cursor, sort_type, uuid.UUID)
            return restored, restored_id
        if sort_type is Decimal:
            return _number(str(value)), restored_id
        if sort_type is bool:
            if not isinstance(value, bool):
                raise TypeError("expected bool")
            return value, restored_id
        return decode_cursor(cursor, str, uuid.UUID)
    except (ValueError, TypeError, OverflowError, RecursionError, InvalidOperation) as exc:
        raise ApiError("invalid_cursor") from exc


def _check_query(resource: ResourceType, query: RecordQuery) -> None:
    allowed = _allowed_fields(resource)
    for item in query.filters:
        field = allowed.get(item.path)
        if field is None:
            raise _unknown_field(item.path, allowed)
        if item.operator not in OPERATORS_FOR_TYPE[field]:
            raise ApiError(
                "invalid_request",
                f"Operator {item.operator} is not allowed on {item.path}.",
            )
    if query.sort is not None:
        sort_path = query.sort[1:] if query.sort.startswith("-") else query.sort
        if sort_path not in allowed and sort_path not in {"updated_at", "created_at", "id"}:
            raise _unknown_field(sort_path, allowed)
        _refuse_string_list_sort(sort_path, allowed)


def _refuse_string_list_sort(sort_path: str, allowed: dict[str, str]) -> None:
    if allowed.get(sort_path) == "string list":
        raise ApiError("invalid_request", f"Cannot sort by {sort_path}.")


def _allowed_fields(resource: ResourceType) -> dict[str, str]:
    return {field.path: field.type for field in resource.filterable_fields}


def _schema_properties(resource: ResourceType) -> set[str]:
    properties = resource.schema.get("properties")
    if isinstance(properties, dict):
        return set(properties)
    return set()


def _unknown_field(path: str, allowed: dict[str, str]) -> ApiError:
    names = sorted(allowed)
    return ApiError(
        "invalid_request",
        f"Unknown field {path}.",
        details={"allowed_fields": names},
    )


def _coerce(raw: str, field_type: str, path: str) -> Any:
    try:
        if field_type == "string":
            return raw
        if field_type == "number":
            return _number(raw)
        if field_type == "boolean":
            return _parse_bool(raw, path)
        return _parse_datetime(raw, path)
    except (InvalidOperation, ValueError) as exc:
        raise ApiError("invalid_request", f"{path} is not a valid {field_type}.") from exc


def _number(raw: str) -> Decimal:
    number = Decimal(raw)
    if number.is_finite() and abs(number.adjusted()) > MAX_EXPONENT:  # Postgres refuses such numbers
        raise ValueError("number out of range")
    return number


def _parse_bool(raw: str, name: str) -> bool:
    lowered = raw.strip().lower()
    if lowered in TRUE_VALUES:
        return True
    if lowered in FALSE_VALUES:
        return False
    raise ApiError("invalid_request", f"{name} must be true or false.")


def _parse_datetime(raw: str, name: str) -> datetime:
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if moment.tzinfo is not None:
            return moment.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:  # the first and last day have no UTC time in some zones
        raise ApiError("invalid_request", f"{name} must be an ISO-8601 time.") from exc
    raise ApiError("invalid_request", f"{name} must include a time zone.")


def _read_path(data: dict[str, Any], path: str) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()
