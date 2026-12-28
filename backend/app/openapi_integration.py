"""Serve the API description of one integration, with its own id in every path and example.

The document is cut out of the one in ``app.openapi``, so both say the same. Each operation also gets
curl commands in ``x-codeSamples``. The API tab of the web app shows those commands.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Iterator
from copy import deepcopy
from typing import Annotated, Any
from urllib.parse import quote, urlencode
from uuid import UUID

from fastapi import Depends, FastAPI, Path
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from starlette.requests import Request

from app.auth.scopes import CONNECTOR_SCOPE, declare_scope
from app.connectors.mount import IntegrationPathId, load_covered_integration
from app.connectors.registry import LoadedConnector, get_enabled
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.errors import ApiError
from app.integrations.models import Integration
from app.openapi import ASSETS_PATH, EMPTY_ICON, SCHEMAS, component_name
from app.settings import load_settings
from app.store.models import Record
from app.store.query import OPERATORS_FOR_TYPE

KEY_PLACEHOLDER = "YOUR_API_KEY"
SAMPLES_KEY = "x-codeSamples"
RESOURCES_KEY = "x-resources"
ID_PARAMETER = "integration_id"
TAG = "Integration docs"

DESCRIPTION = """\
This document describes one integration of the {connector} connector, and nothing else. Its id is already
in every path and example.

**Access.** Send an API key as `Authorization: Bearer <key>` or `X-API-Key: <key>`. Put it in place of
`{placeholder}` in the examples. The key must reach this integration. Reading needs the `read` permission, and
every other method needs `write`.

**Errors.** Every error has the body `{{"error": {{code, message, hint, details, request_id}}}}`. Decide by
`code`, and do what `hint` says. Each operation lists the codes it can return.

**Lists.** A list returns `{{"items": [...], "next_cursor": ...}}`. Send `next_cursor` back as `cursor`,
with the same filters, until it is `null`.

**Stored records.** These are the resources that can be read under `records/`:

{resources}
"""

ConnectorSlug = Annotated[
    str, Path(description="The `connector_slug` of the integration.", examples=["mailbox"])
]


def _covered_integration(request: Request, slug: ConnectorSlug, integration_id: IntegrationPathId) -> Integration:
    """Check the caller as the other endpoints do. The status does not matter: nothing is called."""

    return load_covered_integration(request, slug, integration_id)


CoveredIntegration = Annotated[Integration, Depends(declare_scope(_covered_integration, CONNECTOR_SCOPE))]


def _connector_of(integration: Integration) -> LoadedConnector:
    connector = get_enabled(integration.connector_slug)
    if connector is None:
        raise ApiError("integration_not_found")
    return connector


def install_integration_docs(app: FastAPI) -> None:
    @app.get(
        "/{slug}-integration/{integration_id}/openapi.json",
        tags=[TAG],
        **endpoint_docs(
            summary="Read the API description of one integration",
            what="Returns an OpenAPI 3.1 document with only the endpoints of this integration. Its id is filled into"
            " every path and example. `x-resources` lists the stored resources with their schema and filterable"
            " fields, and `x-codeSamples` of an operation has curl commands.",
            when="Use it when you work with one integration, instead of the whole `/openapi.json`. It also works while"
            " the integration is a draft, paused or disconnected.",
            side_effects="None. It only reads.",
            errors={"integration_not_found": "No integration of this connector has this id."},
            response_description="The OpenAPI document.",
            response_example={
                "openapi": "3.1.0",
                "info": {"title": "Mailbox: Support inbox", "version": "0.1.0"},
                "paths": {"/mailbox-integration/7c9e6679-7425-40de-944b-e07fc1f90ae7/records/{resource}": {}},
            },
        ),
    )
    def integration_openapi(integration: CoveredIntegration) -> dict[str, Any]:
        return build_integration_openapi(app.openapi(), integration, _connector_of(integration))

    @app.get(
        "/{slug}-integration/{integration_id}/docs",
        response_class=HTMLResponse,
        tags=[TAG],
        **endpoint_docs(
            summary="Open the docs page of one integration",
            what="Returns a Swagger UI page that shows the `openapi.json` of this integration.",
            when="Open it in a browser that is signed in to the web app. A program reads `openapi.json` instead.",
            side_effects="None. It only reads.",
            errors={"integration_not_found": "No integration of this connector has this id."},
            response_description="A web page.",
            response_example="<!DOCTYPE html><html><head><title>Mailbox API</title></head></html>",
        ),
    )
    def integration_swagger_ui(integration: CoveredIntegration) -> HTMLResponse:
        connector = _connector_of(integration)
        return get_swagger_ui_html(
            openapi_url=f"/{connector.slug}-integration/{integration.id}/openapi.json",
            title=f"{connector.name} API",
            swagger_js_url=f"{ASSETS_PATH}/swagger-ui-bundle.js",
            swagger_css_url=f"{ASSETS_PATH}/swagger-ui.css",
            swagger_favicon_url=EMPTY_ICON,
        )


def build_integration_openapi(
    full: dict[str, Any], integration: Integration, connector: LoadedConnector
) -> dict[str, Any]:
    """Cut one integration out of the full document, which is not changed."""

    prefix = f"/{connector.slug}-integration/{{{ID_PARAMETER}}}/"
    paths = {path: deepcopy(item) for path, item in full["paths"].items() if path.startswith(prefix)}
    example_ids: set[str] = set()
    for _, _, operation in _operations(paths):
        example_ids |= _remove_id_parameter(operation)

    integration_id = str(integration.id)
    schemas = _used_schemas(paths, full["components"]["schemas"])
    used_schemes = {name for _, _, operation in _operations(paths) for option in operation["security"] for name in option}
    document = {
        "openapi": full["openapi"],
        "info": {
            "title": f"{connector.name}: {integration.name}",
            "version": full["info"]["version"],
            "description": DESCRIPTION.format(
                connector=connector.name, placeholder=KEY_PLACEHOLDER, resources=_resources_text(connector)
            ),
        },
        "servers": [{"url": _public_url(), "description": "This install."}],
        "tags": [{"name": connector.name, "description": connector.description}],
        "paths": _with_own_id(paths, integration_id, example_ids),
        "components": {
            "schemas": _with_own_id(schemas, integration_id, example_ids),
            "securitySchemes": {
                name: scheme for name, scheme in full["components"]["securitySchemes"].items() if name in used_schemes
            },
        },
        RESOURCES_KEY: _resources(connector),
    }
    _add_samples(document["paths"], connector, integration.id)
    return document


def _public_url() -> str:
    return load_settings().PUBLIC_URL.rstrip("/")


def _operations(paths: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, item in paths.items():
        for method, operation in item.items():
            yield path, method.upper(), operation


def _remove_id_parameter(operation: dict[str, Any]) -> set[str]:
    """Drop the path parameter that is filled in, and return the made-up ids it gave as examples."""

    examples: set[str] = set()
    kept = []
    for parameter in operation.get("parameters", []):
        if parameter["in"] == "path" and parameter["name"] == ID_PARAMETER:
            examples |= {str(example) for example in parameter["schema"].get("examples", [])}
        else:
            kept.append(parameter)
    operation["parameters"] = kept
    return examples


def _used_schemas(paths: dict[str, Any], schemas: dict[str, Any]) -> dict[str, Any]:
    """Return the schemas that the paths refer to, directly or through another schema."""

    used: dict[str, Any] = {}
    waiting = list(_referenced(paths))
    while waiting:
        name = waiting.pop()
        if name in used or name not in schemas:
            continue
        used[name] = deepcopy(schemas[name])
        waiting += _referenced(used[name])
    return dict(sorted(used.items()))


def _referenced(node: Any) -> Iterator[str]:
    if isinstance(node, str) and node.startswith(SCHEMAS):
        yield node.removeprefix(SCHEMAS).split("/")[0]
    elif isinstance(node, list):
        for item in node:
            yield from _referenced(item)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _referenced(value)


def _with_own_id(node: Any, integration_id: str, example_ids: set[str]) -> Any:
    """Return a copy that names this integration wherever the full document names a made-up one."""

    if isinstance(node, str):
        node = node.replace(f"{{{ID_PARAMETER}}}", integration_id)
        for example_id in example_ids:
            node = node.replace(example_id, integration_id)
        return node
    if isinstance(node, list):
        return [_with_own_id(item, integration_id, example_ids) for item in node]
    if not isinstance(node, dict):
        return node
    changed: dict[str, Any] = {}
    for key, value in node.items():
        new_value = _with_own_id(value, integration_id, example_ids)
        if key == ID_PARAMETER:  # a value in an example, or the schema of the field
            if isinstance(value, str):
                new_value = integration_id
            elif isinstance(value, dict) and "examples" in value:
                new_value["examples"] = [integration_id]
        changed[_with_own_id(key, integration_id, example_ids)] = new_value
    return changed


def _resources(connector: LoadedConnector) -> list[dict[str, Any]]:
    return [
        {
            "name": resource.name,
            "schema": {"$ref": SCHEMAS + component_name(connector, f"{resource.name}.data")},
            "filterable_fields": [
                {"path": field.path, "type": field.type, "operators": sorted(OPERATORS_FOR_TYPE[field.type])}
                for field in resource.filterable_fields
            ],
            "searchable_fields": list(resource.searchable_fields),
        }
        for resource in connector.resource_types
    ]


def _resources_text(connector: LoadedConnector) -> str:
    lines = []
    for resource in connector.resource_types:
        fields = ", ".join(f"`{name}`" for name in resource.schema.get("properties", {})) or "not declared"
        filters = ", ".join(f"`{field.path}` ({field.type})" for field in resource.filterable_fields) or "none"
        searched = ", ".join(f"`{path}`" for path in resource.searchable_fields) or "none"
        lines.append(f"- `{resource.name}`. Fields: {fields}. Filterable: {filters}. Searched by `q`: {searched}.")
    return "\n".join(lines)


def _add_samples(paths: dict[str, Any], connector: LoadedConnector, integration_id: UUID) -> None:
    """Give each operation its curl commands: one, or one for each resource. Leave out those that cannot work."""

    for path, method, operation in _operations(paths):
        if "{resource}" not in path:
            choices: list[dict[str, str]] = [{}]
        else:
            choices = [{"resource": resource.name} for resource in connector.resource_types]
        samples = []
        for chosen in choices:
            if "{external_id}" in path:
                stored = _newest_external_id(integration_id, chosen["resource"])
                if stored is None:
                    continue  # a command with a made-up id would only be answered with 404
                chosen["external_id"] = stored
            command = _curl(path, method, operation, chosen)
            if command is not None:
                label = f"curl, {chosen['resource']}" if chosen else "curl"
                samples.append({"lang": "Shell", "label": label, "source": command})
        if samples:
            operation[SAMPLES_KEY] = samples


def _newest_external_id(integration_id: UUID, resource: str) -> str | None:
    """Return the id of a record that exists, so that the command finds one."""

    query = (
        select(Record.external_id)
        .where(
            Record.integration_id == integration_id,
            Record.resource_type == resource,
            Record.deleted_at.is_(None),
            ~Record.external_id.contains("/"),  # the read-one path does not match an id with a slash
        )
        .order_by(Record.updated_at.desc())
        .limit(1)
    )
    with get_session_factory()() as session:
        return session.scalar(query)


def _curl(path: str, method: str, operation: dict[str, Any], chosen: dict[str, str]) -> str | None:
    """Write a command with everything that is required and nothing else."""

    query: dict[str, str] = {}
    headers = {"Authorization": f"Bearer {KEY_PLACEHOLDER}"}
    for parameter in operation["parameters"]:
        name = parameter["name"]
        value = chosen.get(name) or _text((parameter["schema"].get("examples") or [name])[0])
        if parameter["in"] == "path":
            path = path.replace(f"{{{name}}}", quote(value, safe=""))
        elif parameter["in"] == "query" and parameter.get("required"):
            query[name] = value
        elif parameter["in"] == "header" and parameter.get("required"):
            headers[name] = value

    data: str | None = None
    if "requestBody" in operation:
        media = operation["requestBody"]["content"].get("application/json")
        if media is None or not media.get("examples"):
            return None  # there is no body to show
        data = json.dumps(next(iter(media["examples"].values()))["value"], ensure_ascii=False)
        headers["Content-Type"] = "application/json"

    url = _public_url() + path + (f"?{urlencode(query)}" if query else "")
    parts = ["curl " + ("" if method == "GET" else f"-X {method} ") + shlex.quote(url)]
    parts += [f"-H {shlex.quote(f'{name}: {value}')}" for name, value in headers.items()]
    if data is not None:
        parts.append(f"-d {shlex.quote(data)}")
    return " \\\n  ".join(parts)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)
