"""The MCP tools. They run the same queries and checks as the HTTP API, for every connector.

A tool names no connector: the kinds of record, their fields and their filters come from what each
connector declares.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from itertools import islice
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.datastructures import QueryParams
from starlette.requests import Request

from app.auth.scopes import check_integration, check_permission
from app.connectors.base import ResourceType
from app.db import get_session_factory
from app.errors import ApiError
from app.integrations.models import Integration
from app.integrations.routes import integrations_query
from app.integrations.store import serialize_integration
from app.logging import set_integration_id
from app.pagination import ListPage, Page, paginate
from app.store.management import integration_and_connector, serialize_resource
from app.store.query import OPERATORS_FOR_TYPE, get_record, list_records, parse_record_query, resource_for

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
# A small request must not cause a lot of work or a huge answer.
MAX_TEXT = 1000
MAX_FILTERS = 50
MAX_VALUES = 200
MAX_PROBLEMS = 20
INTEGRATION_FIELDS = (
    "id",
    "connector_slug",
    "name",
    "status",
    "last_sync_at",
    "last_error",
    "last_error_hint",
)
Operator = Literal["eq", "in", "gt", "gte", "lt", "lte", "contains"]
Status = Literal[
    "draft", "connecting", "active", "paused", "error", "disconnected", "deleting"
]


Text = Annotated[str, Field(max_length=MAX_TEXT)]
Value = bool | int | float | Text


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PageArguments(Arguments):
    limit: int = Field(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description="How many items to return.")
    cursor: str | None = Field(
        None, description="next_cursor of the previous answer, to get the next page of the same call."
    )

    def page(self) -> Page:
        return Page(self.limit, self.cursor)


class IntegrationArguments(Arguments):
    integration_id: UUID = Field(description="The id of the integration, from list_integrations.")


class ListIntegrationsArguments(PageArguments):
    connector_slug: Text | None = Field(None, description="Return only integrations of this connector.")
    status: Status | None = Field(None, description="Return only integrations with this status.")


class RecordFilter(Arguments):
    field: Text = Field(description="A path from filterable_fields of list_resource_types.")
    operator: Operator = Field(
        "eq",
        description="One of the operators that list_resource_types gives for the field. contains looks for a part of"
        " a text, or for one item of a list. in matches any of several values.",
    )
    value: Value | Annotated[list[Value], Field(min_length=1, max_length=MAX_VALUES)] = Field(
        description="The value to compare with: a list for the operator in, one value for every other. A time is"
        " ISO 8601 with a time zone, such as 2026-01-31T00:00:00Z."
    )


class QueryRecordsArguments(IntegrationArguments, PageArguments):
    resource_type: Text = Field(description="The kind of record: a name from list_resource_types.")
    filters: list[RecordFilter] = Field(default=[], max_length=MAX_FILTERS, description="Conditions that must all match.")
    q: Text | None = Field(
        None,
        description="Words to search for. Every word must be in the record. Only for a resource type that is"
        " searchable.",
    )
    fields: Annotated[list[Text], Field(max_length=MAX_VALUES)] | None = Field(
        None, description="Return only these keys of data. Use it to keep long texts out of a list."
    )
    sort: Text | None = Field(
        None,
        description="A filterable field, updated_at or created_at. Put - in front for the reverse order. The default"
        " is -updated_at, the newest change first.",
    )
    changed_since: Text | None = Field(
        None,
        description="Return only records that changed here at or after this time, oldest change first, and also"
        " deleted ones: deleted_at is set and data is null. ISO 8601 with a time zone.",
    )


class ReadRecordArguments(IntegrationArguments):
    resource_type: Text = Field(description="The kind of record: a name from list_resource_types.")
    external_id: Text = Field(description="external_id of the record, from query_records.")


def list_integrations(request: Request, arguments: ListIntegrationsArguments) -> ListPage:
    with get_session_factory()() as session:
        return paginate(
            session,
            integrations_query(request, connector=arguments.connector_slug, status=arguments.status),
            arguments.page(),
            sort=Integration.created_at,
            row_id=Integration.id,
            serialize=_integration,
        )


def _integration(integration: Integration) -> dict[str, Any]:
    known = serialize_integration(integration)
    return {name: known[name] for name in INTEGRATION_FIELDS}


def list_resource_types(request: Request, arguments: IntegrationArguments) -> dict[str, Any]:
    integration = _reachable(request, arguments.integration_id)
    _, connector = integration_and_connector(integration.id)
    declared = sorted(connector.resource_types, key=lambda resource: resource.name)
    return {"items": [_resource_type(integration.id, resource) for resource in declared]}


def _resource_type(integration_id: UUID, resource: ResourceType) -> dict[str, Any]:
    known = serialize_resource(integration_id, resource)
    properties = resource.schema.get("properties") or {}
    return {
        **known,
        "fields": {
            name: (properties.get(name) or {}).get("description", "") for name in known["fields"]
        },
        "filterable_fields": [
            {**field, "operators": sorted(OPERATORS_FOR_TYPE[field["type"]])}
            for field in known["filterable_fields"]
        ],
    }


def query_records(request: Request, arguments: QueryRecordsArguments) -> ListPage:
    integration = _reachable(request, arguments.integration_id)
    resource = resource_for(integration.connector_slug, arguments.resource_type)
    query = parse_record_query(_query_params(arguments), resource)
    return list_records(
        integration.id, integration.connector_slug, resource.name, query, arguments.page()
    )


def _query_params(arguments: QueryRecordsArguments) -> QueryParams:
    """The same query as the HTTP API gets, so both understand and refuse the same things."""

    params = [(f"{item.field}[{item.operator}]", _filter_value(item)) for item in arguments.filters]
    for name in ("q", "sort", "changed_since"):
        value = getattr(arguments, name)
        if value is not None:
            params.append((name, value))
    if arguments.fields is not None:
        params.append(("fields", ",".join(arguments.fields)))
    return QueryParams(params)


def _filter_value(item: RecordFilter) -> str:
    if isinstance(item.value, list) != (item.operator == "in"):
        raise ApiError(
            "invalid_request",
            f"The filter on {item.field} needs a list with the operator in, and one value with every other.",
        )
    if not isinstance(item.value, list):
        return _text(item.value)
    values = [_text(value) for value in item.value]
    if any("," in value for value in values):
        raise ApiError(
            "invalid_request",
            f"A value of the filter on {item.field} has a comma, which the operator in cannot match.",
            hint="Use one call with the operator eq for each value.",
        )
    return ",".join(values)


def _text(value: bool | int | float | str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def read_record(request: Request, arguments: ReadRecordArguments) -> dict[str, Any]:
    integration = _reachable(request, arguments.integration_id)
    return get_record(
        integration.id, integration.connector_slug, arguments.resource_type, arguments.external_id
    )


def _reachable(request: Request, integration_id: UUID) -> Integration:
    check_integration(request, integration_id)
    integration, _connector = integration_and_connector(integration_id)
    return integration


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    arguments: type[Arguments]
    run: Callable[[Request, Any], Any]
    not_found_hint: str | None = None


TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in (
        Tool(
            "list_integrations",
            "List integrations",
            "List the connected accounts that this API key can reach, newest first. Start here: the other tools need"
            " the id of an integration. status is active when it syncs, last_sync_at tells how fresh its records are,"
            " and last_error tells why it does not sync.",
            ListIntegrationsArguments,
            list_integrations,
        ),
        Tool(
            "list_resource_types",
            "List resource types",
            "List the kinds of record that an integration stores, with how many there are, what each field means,"
            " which fields can be filtered with which operators, and whether text search works. Call it before"
            " query_records.",
            IntegrationArguments,
            list_resource_types,
        ),
        Tool(
            "query_records",
            "Query records",
            "Find stored records of one kind with filters, text search, or both. The answer has items and next_cursor;"
            " next_cursor is null on the last page. The content of a record is in data. Name only the fields you need"
            " when records are long.",
            QueryRecordsArguments,
            query_records,
            "Call list_resource_types to get the names of the resource types.",
        ),
        Tool(
            "read_record",
            "Read a record",
            "Read one stored record in full, by its resource type and external_id.",
            ReadRecordArguments,
            read_record,
            "Get the resource type from list_resource_types and the external_id from query_records. The record may"
            " also have been deleted at the provider.",
        ),
    )
}


def call_tool(tool: Tool, request: Request, arguments: dict[str, Any]) -> dict[str, Any]:
    """Check the arguments and the permission, then run the tool. Raises ``ApiError``."""

    _note_integration(request, arguments.get("integration_id"))
    check_permission(request, "read")
    if _has_nul(arguments):
        raise ApiError("invalid_request", "A text has a NUL character, which is never stored.")
    try:
        parsed = tool.arguments.model_validate(arguments)
    except ValidationError as exc:
        # Only the place and the message: the input can hold a secret that the caller sent.
        details = [
            {"field": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
            for error in islice(exc.errors(include_url=False, include_context=False), MAX_PROBLEMS)
        ]
        raise ApiError("validation_failed", "The arguments are not valid.", details=details) from None
    try:
        answer: dict[str, Any] = tool.run(request, parsed)
        return answer
    except ApiError as exc:
        # The usual hints of these speak of paths.
        if exc.code == "integration_not_found":
            exc.hint = "Call list_integrations to get the ids that this key can reach."
        elif exc.code == "connector_not_found":
            exc.hint = "The connector of this integration is not enabled any more. Ask an admin of this install."
        elif exc.code == "not_found" and tool.not_found_hint is not None:
            exc.hint = tool.not_found_hint
        raise


def _note_integration(request: Request, integration_id: Any) -> None:
    """Name the integration in the logs before any check, so that a refused call is found there too."""

    try:
        known = UUID(integration_id)
    except (ValueError, TypeError, AttributeError):
        return
    request.state.integration_id = known
    set_integration_id(str(known))


def _has_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(item) for pair in value.items() for item in pair)
    if isinstance(value, list):
        return any(_has_nul(item) for item in value)
    return False
