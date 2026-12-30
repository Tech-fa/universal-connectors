"""Build /openapi.json and serve Swagger UI and ReDoc.

The document covers the management API, every enabled connector's own endpoints and its record
endpoints. Access, idempotency and the common error codes are read from each route's dependencies,
so the text says what the code does. The rest comes from ``endpoint_docs`` on the route.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from copy import deepcopy
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts

from app.auth.middleware import PUBLIC_API, SAFE_METHODS, is_integration_docs_path, needs_session
from app.auth.scopes import ScopeRule, scope_rule_of
from app.auth.service import CSRF_HEADER, SESSION_COOKIE
from app.connectors.registry import LoadedConnector, enabled_connectors, get_enabled
from app.endpoint_docs import DOCS_KEY
from app.errors import ERROR_CODES, ApiError, ErrorBody
from app.idempotency import HEADER as IDEMPOTENCY_HEADER
from app.idempotency import MAX_KEY_LENGTH, refuse_idempotency_key, require_idempotency
from app.pagination import page_params
from app.security_headers import is_oauth_callback_path
from app.store.management import list_integration_records
from app.store.query import OPERATORS_FOR_TYPE
from app.store.routes import list_stored_records, read_stored_record

ASSETS_DIR = Path(__file__).resolve().parent / "api_docs"
ASSETS_PATH = "/docs/assets"
ASSETS = {
    "swagger-ui-bundle.js": "text/javascript",
    "swagger-ui.css": "text/css",
    "redoc.standalone.js": "text/javascript",
}
EMPTY_ICON = "data:,"
SCHEMAS = "#/components/schemas/"
CONNECTOR_PATH = re.compile(r"^/(?P<slug>[^/]+)-integration/")
REQUEST_ID_EXAMPLE = "0b0f5c1e-6b8e-4a53-9d43-3f1f6a2b7c8d"

DESCRIPTION = """\
Universal Connectors connects accounts at other providers and gives one API to use them. This
document is complete: a program can use the API with nothing else.

**Two groups of paths.** `/api/...` manages connectors, integrations and the call log, and can read
the stored records of any integration.
`/{slug}-integration/{integration_id}/...` uses one integration: the endpoints of its connector, and
the records that were copied from the provider. An integration is one connected account.

**First steps.** Call `GET /api/connectors` to see what can be connected, `GET /api/integrations` to
find an integration that is `active`, then call its paths with the `id` as `{integration_id}`.
`GET /{slug}-integration/{integration_id}/openapi.json` describes that one integration, with its id filled in.

**Access.** Send an API key as `Authorization: Bearer <key>` or `X-API-Key: <key>`. A key has
permissions (`read`, `write`, `manage`) and reaches all integrations, those of one connector, or a list
of ids. Permissions do not include each other. A signed-in browser uses the `uc_session` cookie on
`/api` only, and sends `X-CSRF-Token` with every write. An admin creates API keys in the web app.

**Errors.** Every error has the body `{"error": {code, message, hint, details, request_id}}`. Decide by
`code`, and do what `hint` says. Each operation lists the codes it can return.

**Lists.** A list returns `{"items": [...], "next_cursor": ...}`. Send `next_cursor` back as `cursor`,
with the same filters, until it is `null`.

**Retries.** Where an operation accepts `Idempotency-Key`, send a new unique value for each piece of
work, and the same value when you retry it.

**Webhooks.** `POST /api/integrations/{integration_id}/webhooks` tells your address when a stored record is
added, updated or deleted, so that you need not poll. That operation says how to verify a signature.

**Request ids.** Every response has an `X-Request-Id` header. You may choose the id by sending that
header with up to 128 letters, digits, `.`, `_`, `:` or `-`.

All times are ISO 8601 with a time zone. All ids are UUIDs unless a field says otherwise.
"""

TAGS = {
    "Connectors": "The connectors of this install, and the form each one needs.",
    "Integrations": "Create, change, test, connect, sync, pause and delete integrations, and read their stored records.",
    "Integration docs": "The API description of one integration, with its id filled in.",
    "Webhooks": "Signed calls to your address when stored records change. Creating a webhook explains how to"
    " verify a signature.",
    "Call log": "What was called, by which key, and how it was answered.",
    "People": "See who has an account, invite a person, and remove one. For a signed-in admin only.",
    "API keys": "Create and manage API keys. For a signed-in admin only.",
    "Sign-in": "Setup, sign-in and sign-out of the web app. API keys cannot use these calls.",
    "System": "Health, the first-run checklist, and the address a provider sends the browser back to.",
}

SECURITY_SCHEMES = {
    "bearerKey": {
        "type": "http",
        "scheme": "bearer",
        "description": "An API key, sent as `Authorization: Bearer <key>`.",
    },
    "headerKey": {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
        "description": "An API key, sent as `X-API-Key: <key>`. `Authorization: Bearer` wins if both are sent.",
    },
    "session": {
        "type": "apiKey",
        "in": "cookie",
        "name": SESSION_COOKIE,
        "description": "The cookie that sign-in sets in the browser.",
    },
    "csrf": {
        "type": "apiKey",
        "in": "header",
        "name": CSRF_HEADER,
        "description": "`csrf_token` from `GET /api/auth/session`. Needed for a write with the session cookie.",
    },
}

# When the common codes are returned. A route's own codes come from its endpoint_docs.
COMMON_ERRORS = {
    "invalid_api_key": "The call has no valid API key or session.",
    "expired_api_key": "The API key that was sent is past its expiry.",
    "revoked_api_key": "The API key that was sent was revoked or replaced.",
    "invalid_csrf_token": "A write with the session cookie has no valid `X-CSRF-Token`. API keys do not need it.",
    "invalid_limit": "`limit` is not from 1 to 500.",
    "invalid_cursor": "`cursor` was not returned by this list.",
    "validation_failed": "A value is missing or has the wrong type. `details` names each field.",
    "https_required": "`PUBLIC_URL` of this install is not https.",
    "idempotency_key_reused": "The same `Idempotency-Key` was sent before with a different body.",
    "idempotency_in_progress": "The first request with this `Idempotency-Key` is still running.",
    "integration_not_found": "No integration of this connector has this id.",
    "integration_not_ready": "The integration is a draft, or its account is not connected yet.",
    "integration_paused": "The integration is paused.",
    "integration_disconnected": "The provider ended the access. The account must be connected again.",
    "integration_deleting": "The integration is being deleted.",
    "internal_error": "The server failed.",
}

FILTER_TYPES: dict[str, dict[str, Any]] = {
    "string": {"type": "string"},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "datetime": {"type": "string", "format": "date-time"},
    "string list": {"type": "string"},
}
FILTER_EXAMPLES: dict[str, Any] = {
    "string": "text",
    "number": 10,
    "boolean": True,
    "datetime": "2026-01-02T03:04:05Z",
    "string list": "text",
}
STORE_SORTS = ("updated_at", "created_at", "id")


class _NoExample(Exception):
    """A field has no example, so none can be built from its parts."""


def install_api_docs(app: FastAPI) -> None:
    """Replace FastAPI's document and its CDN pages. The app must be made with no docs URLs."""

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = build_openapi(app)
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]

    @app.get("/docs", include_in_schema=False)
    def swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title=app.title,
            swagger_js_url=f"{ASSETS_PATH}/swagger-ui-bundle.js",
            swagger_css_url=f"{ASSETS_PATH}/swagger-ui.css",
            swagger_favicon_url=EMPTY_ICON,
        )

    @app.get("/redoc", include_in_schema=False)
    def redoc() -> HTMLResponse:
        return get_redoc_html(
            openapi_url="/openapi.json",
            title=app.title,
            redoc_js_url=f"{ASSETS_PATH}/redoc.standalone.js",
            redoc_favicon_url=EMPTY_ICON,
            with_google_fonts=False,
        )

    @app.get(ASSETS_PATH + "/{name}", include_in_schema=False)
    def docs_asset(name: str) -> FileResponse:
        if name not in ASSETS:
            raise ApiError("not_found")
        return FileResponse(ASSETS_DIR / name, media_type=ASSETS[name])


def build_openapi(app: FastAPI) -> dict[str, Any]:
    connectors = enabled_connectors()
    tags = [{"name": name, "description": text} for name, text in TAGS.items()]
    tags += [
        {"name": item.name, "description": item.description} for item in connectors if item.name not in TAGS
    ]
    document = get_openapi(
        title=app.title,
        version=package_version("universal-connectors"),
        description=DESCRIPTION,
        routes=app.routes,
        tags=tags,
        servers=[{"url": "/", "description": "This install."}],
    )
    components = document.setdefault("components", {})
    components["securitySchemes"] = deepcopy(SECURITY_SCHEMES)
    schemas = components.setdefault("schemas", {})
    error_body = ErrorBody.model_json_schema(ref_template=SCHEMAS + "{model}")
    schemas.update(error_body.pop("$defs"))
    schemas["ErrorBody"] = error_body

    if "RecordOut" in schemas:  # the record endpoints are mounted
        for connector in connectors:
            _add_record_schemas(connector, schemas)
    for route in documented_routes(app):
        for method in route.methods or ():
            operation = document["paths"][route.path_format][method.lower()]
            _finish_operation(operation, route, method, schemas)

    for schema in schemas.values():
        _fill_field_examples(schema, schemas)
    _fill_field_examples(document["paths"], schemas)
    return document


def documented_routes(app: FastAPI) -> Iterator[RouteContext]:
    for route in iter_route_contexts(app.routes):
        if isinstance(route.original_route, APIRoute) and route.include_in_schema:
            yield route


def _finish_operation(
    operation: dict[str, Any], route: RouteContext, method: str, schemas: dict[str, Any]
) -> None:
    operation.pop(DOCS_KEY, None)
    # Read from the route: FastAPI drops null values from what it copies into the operation.
    docs: dict[str, Any] = (route.openapi_extra or {}).get(DOCS_KEY) or {}
    path = str(route.path_format)
    calls = set(_dependency_calls(route.dependant))
    match = CONNECTOR_PATH.match(path)
    connector = get_enabled(match["slug"]) if match else None
    parameters = operation.setdefault("parameters", [])

    # Before the connector's own parameters are added: those are checked with 400, not 422.
    errors = _common_errors(operation, path, method, calls, connector)
    for code, text in (docs.get("errors") or {}).items():
        errors.setdefault(code, []).append(text)

    checked = _checked_parameters(operation, is_connector=match is not None)
    if connector is not None and route.endpoint in (list_stored_records, read_stored_record):
        _describe_records(operation, connector, schemas, is_list=route.endpoint is list_stored_records)
    if route.endpoint is list_integration_records:
        parameters += _any_record_parameters()
    if require_idempotency in calls:
        parameters.append(_idempotency_parameter())
    if not parameters:
        del operation["parameters"]

    keys_only = match is not None and not is_integration_docs_path(path)
    operation["security"] = _security(path, method, keys_only=keys_only)
    operation["description"] = _description(docs, path, method, calls, sorted(errors))
    _add_examples(operation, docs, schemas)
    details = {
        "scope_missing": {"missing_scope": _permission(calls, method)},
        "validation_failed": [_validation_example(operation, checked)],
    }
    _add_error_responses(operation, errors, details)


def _dependency_calls(dependant: Any) -> Iterator[Callable[..., Any]]:
    for dependency in dependant.dependencies:
        if dependency.call is not None:
            yield dependency.call
        yield from _dependency_calls(dependency)


def _scope_rule(calls: set[Callable[..., Any]]) -> ScopeRule | None:
    return next((rule for call in calls if (rule := scope_rule_of(call)) is not None), None)


def _permission(calls: set[Callable[..., Any]], method: str) -> str:
    rule = _scope_rule(calls)
    return rule.permission(method) if rule is not None else "read"


def _security(path: str, method: str, *, keys_only: bool) -> list[dict[str, list[str]]]:
    keys: list[dict[str, list[str]]] = [{"bearerKey": []}, {"headerKey": []}]
    if keys_only:
        return keys
    if (method, path) in PUBLIC_API:
        return []
    session: dict[str, list[str]] = {"session": []}
    if method not in SAFE_METHODS:
        session["csrf"] = []
    return [session] if needs_session(method, path) else [*keys, session]


def _access_text(path: str, method: str, calls: set[Callable[..., Any]]) -> str | None:
    if (method, path) in PUBLIC_API:
        if needs_session(method, path):
            return "Public. Do not send an API key: the call refuses one with `forbidden`."
        return "Public. No API key and no session is needed."
    if needs_session(method, path):
        return "Needs a signed-in web session. An API key is refused with `forbidden`."
    rule = _scope_rule(calls)
    if rule is None:
        return None
    key = f"an API key with the `{rule.permission(method)}` permission"
    if rule.reach == "integration":
        key += (
            " that reaches this integration: its `integrations` scope is `all`, the slug of the connector,"
            " or a list that has this id"
        )
    elif rule.reach == "all":
        key += " and the `integrations` scope `all`"
    if CONNECTOR_PATH.match(path) and not is_integration_docs_path(path):
        return f"Needs {key}. A web session is not accepted."
    return f"Needs a signed-in web session, or {key}."


def _idempotency_text(calls: set[Callable[..., Any]]) -> str:
    if require_idempotency in calls:
        return (
            f"Accepts `{IDEMPOTENCY_HEADER}`. The same key, path and body within 24 hours get the first answer,"
            " and the work is done once. An answer that says the work did not run and may be tried again"
            " is not stored, so the same key can run the work later. A `conflict` answer stays stored."
            " Without the header, a repeated call runs again."
        )
    if refuse_idempotency_key in calls:
        return (
            f"Refuses `{IDEMPOTENCY_HEADER}`, because the answer holds a secret that must not be stored."
            " A repeated call runs again."
        )
    return f"Does not use `{IDEMPOTENCY_HEADER}`. A repeated call runs again."


def _description(
    docs: dict[str, Any], path: str, method: str, calls: set[Callable[..., Any]], codes: list[str]
) -> str:
    """Join the sections. A missing one is left out, so the documentation test reports it."""

    sections = (
        ("When to use it", docs.get("when")),
        ("Side effects", docs.get("side_effects")),
        ("Access", _access_text(path, method, calls)),
        ("Idempotency", _idempotency_text(calls)),
        ("Error codes", ", ".join(f"`{code}`" for code in codes)),
    )
    parts = [docs.get("what") or ""] + [f"**{title}:** {text}" for title, text in sections if text]
    return "\n\n".join(part for part in parts if part)


def _common_errors(
    operation: dict[str, Any],
    path: str,
    method: str,
    calls: set[Callable[..., Any]],
    connector: LoadedConnector | None,
) -> dict[str, list[str]]:
    codes: list[str] = []
    errors: dict[str, list[str]] = {}
    public = (method, path) in PUBLIC_API
    session_only = needs_session(method, path)
    if session_only or not public:
        codes += ["invalid_api_key", "expired_api_key", "revoked_api_key"]
    if session_only:
        errors["forbidden"] = ["The call was made with an API key."]
    elif not public and _scope_rule(calls) is not None:
        errors["scope_missing"] = [
            f"The API key lacks the `{_permission(calls, method)}` permission or does not reach the"
            " integration. `details.missing_scope` names what is missing."
        ]
    if not public and connector is None and method not in SAFE_METHODS:
        codes.append("invalid_csrf_token")
    if page_params in calls:
        codes += ["invalid_limit", "invalid_cursor"]
    is_connector = CONNECTOR_PATH.match(path) is not None
    if "requestBody" in operation or _checked_parameters(operation, is_connector=is_connector):
        codes.append("validation_failed")
    if is_oauth_callback_path(path):
        codes.append("https_required")
    if require_idempotency in calls:
        errors["invalid_request"] = [
            f"`{IDEMPOTENCY_HEADER}` is empty, longer than {MAX_KEY_LENGTH} characters, or has control characters."
        ]
        codes += ["idempotency_key_reused", "idempotency_in_progress"]
    if refuse_idempotency_key in calls:
        errors["invalid_request"] = [f"The call was sent with `{IDEMPOTENCY_HEADER}`."]
    if connector is not None:
        codes += [
            "integration_not_found",
            "integration_not_ready",
            "integration_paused",
            "integration_disconnected",
            "integration_deleting",
        ]
        if connector.oauth:  # the access token is refreshed before the handler runs
            errors.setdefault("invalid_request", []).append("The provider refused to refresh the access token.")
            errors["conflict"] = ["The status of the integration changed while the access token was refreshed."]
            errors["service_unavailable"] = ["The provider could not refresh the access token now."]
    codes.append("internal_error")
    errors.update({code: [COMMON_ERRORS[code]] for code in codes})
    if connector is not None:
        errors["invalid_api_key"] = ["The call has no valid API key."]
    return errors


def _checked_parameters(operation: dict[str, Any], *, is_connector: bool) -> list[str]:
    """Return the parameters that FastAPI checks: those that are required or not free text."""

    checked: list[str] = []
    for parameter in operation.get("parameters", []):
        if is_connector and parameter["name"] == "integration_id":
            continue  # any text is accepted, and one that is not an id is integration_not_found
        schema = parameter.get("schema") or {}
        typed = any(
            part.get("type") not in ("string", "null") or part.keys() & {"format", "pattern", "minLength", "maxLength"}
            for part in schema.get("anyOf") or [schema]
        )
        if typed or (parameter["in"] != "path" and parameter.get("required")):
            checked.append(parameter["name"])
    return checked


def _idempotency_parameter() -> dict[str, Any]:
    return {
        "name": IDEMPOTENCY_HEADER,
        "in": "header",
        "required": False,
        "description": "A unique value for this piece of work, such as a new UUID. Send it again to retry safely.",
        "schema": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_KEY_LENGTH,
            "examples": ["5f0c2f5e-8f0b-4c55-9d0c-0f6f4b2f7a10"],
        },
    }


def _add_examples(operation: dict[str, Any], docs: dict[str, Any], schemas: dict[str, Any]) -> None:
    for media in (operation.get("requestBody") or {}).get("content", {}).values():
        _add_example(media, docs.get("request_example"), "A full request", schemas)
    for status, response in operation["responses"].items():
        if not status.startswith("2"):
            continue
        for media in (response.get("content") or {}).values():
            _add_example(media, docs.get("response_example"), "A full answer", schemas)


def _add_example(media: dict[str, Any], given: Any, summary: str, schemas: dict[str, Any]) -> None:
    if media.get("examples") or "example" in media:
        return
    if given is None:
        try:
            given = compose_example(media.get("schema") or {}, schemas)
        except _NoExample:
            return  # the documentation test names the field
    media["examples"] = {"example": {"summary": summary, "value": deepcopy(given)}}


def _add_error_responses(
    operation: dict[str, Any], errors: dict[str, list[str]], details: dict[str, Any]
) -> None:
    by_status: dict[int, list[str]] = {}
    for code in sorted(errors):
        by_status.setdefault(ERROR_CODES[code].status, []).append(code)
    for status, codes in sorted(by_status.items()):
        lines = [f"- `{code}`: {' '.join(errors[code])}" for code in codes]
        examples = {code: _error_example(code, details.get(code)) for code in codes}
        operation["responses"][str(status)] = _error_content("\n".join(lines), examples)
    operation["responses"].pop("default", None)  # put it last
    operation["responses"]["default"] = _error_content(
        "Any other error. It has the same body.", {"internal_error": _error_example("internal_error", None)}
    )


def _error_content(description: str, examples: dict[str, Any]) -> dict[str, Any]:
    return {
        "description": description,
        "content": {"application/json": {"schema": {"$ref": SCHEMAS + "ErrorBody"}, "examples": examples}},
    }


def _validation_example(operation: dict[str, Any], checked: list[str]) -> dict[str, str]:
    for media in (operation.get("requestBody") or {}).get("content", {}).values():
        for example in (media.get("examples") or {}).values():
            if isinstance(example["value"], dict) and example["value"]:
                return {"field": str(next(iter(example["value"]))), "message": "Field required"}
    return {"field": checked[0] if checked else "body", "message": "The value has the wrong form"}


def _error_example(code: str, details: Any) -> dict[str, Any]:
    known = ERROR_CODES[code]
    error = {
        "code": code,
        "message": known.message,
        "hint": known.hint,
        "details": details,
        "request_id": REQUEST_ID_EXAMPLE,
    }
    return {"summary": known.message, "value": {"error": error}}


def compose_example(schema: dict[str, Any], schemas: dict[str, Any], _seen: tuple[str, ...] = ()) -> Any:
    """Build an example from the examples of the fields. Raise when one has none."""

    if schema.get("examples"):
        return deepcopy(schema["examples"][0])
    reference = schema.get("$ref")
    if isinstance(reference, str):
        if reference in _seen:
            raise _NoExample
        return compose_example(_resolve(reference, schemas), schemas, (*_seen, reference))
    for option in [*schema.get("anyOf", []), *schema.get("oneOf", [])]:
        try:
            return compose_example(option, schemas, _seen)
        except _NoExample:
            continue
    if schema.get("properties"):
        return {name: compose_example(field, schemas, _seen) for name, field in schema["properties"].items()}
    if isinstance(schema.get("items"), dict):
        return [compose_example(schema["items"], schemas, _seen)]
    raise _NoExample


def _resolve(reference: str, schemas: dict[str, Any]) -> dict[str, Any]:
    target: Any = {"components": {"schemas": schemas}}
    for part in reference.removeprefix("#/").split("/"):
        target = target.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(target, dict) else None
    if not isinstance(target, dict):
        raise _NoExample
    return target


def _fill_field_examples(node: Any, schemas: dict[str, Any]) -> None:
    """Give a field that holds other fields an example made of theirs."""

    if isinstance(node, list):
        for item in node:
            _fill_field_examples(item, schemas)
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if key in ("examples", "example", "default", "enum", "const"):
            continue
        _fill_field_examples(value, schemas)
        if key == "properties" and isinstance(value, dict):
            for field in value.values():
                if isinstance(field, dict) and not field.get("examples"):
                    try:
                        field["examples"] = [compose_example(field, schemas)]
                    except _NoExample:
                        pass  # the documentation test names the field


def component_name(connector: LoadedConnector, name: str) -> str:
    return f"{connector.slug}.{name}"


def _add_record_schemas(connector: LoadedConnector, schemas: dict[str, Any]) -> None:
    """Describe the records of each resource with the schema the connector declares for them."""

    for resource in connector.resource_types:
        data_name = component_name(connector, f"{resource.name}.data")
        data = _embed(deepcopy(resource.schema), SCHEMAS + data_name)
        data.pop("$schema", None)
        data.pop("$id", None)
        data.pop("required", None)  # the "fields" parameter can leave any of them out
        schemas[data_name] = data
        record = deepcopy(schemas["RecordOut"])
        record["title"] = f"{connector.name} {resource.name}"
        record["properties"]["resource_type"].update(enum=[resource.name], examples=[resource.name])
        record["properties"]["data"] = {
            "anyOf": [{"$ref": SCHEMAS + data_name}, {"type": "null"}],
            "description": record["properties"]["data"]["description"],
        }
        schemas[component_name(connector, resource.name)] = record


def _embed(node: Any, base: str) -> Any:
    """Point the local references of a schema at its new place in the document."""

    if isinstance(node, list):
        return [_embed(item, base) for item in node]
    if not isinstance(node, dict):
        return node
    return {
        key: base + value.removeprefix("#")
        if key == "$ref" and isinstance(value, str) and value.startswith("#")
        else _embed(value, base)
        for key, value in node.items()
    }


def _describe_records(
    operation: dict[str, Any], connector: LoadedConnector, schemas: dict[str, Any], *, is_list: bool
) -> None:
    names = [resource.name for resource in connector.resource_types]
    for parameter in operation["parameters"]:
        if parameter["name"] == "resource":
            parameter["schema"].update(enum=names, examples=[names[0]])
    options = [{"$ref": SCHEMAS + component_name(connector, name)} for name in names]
    record = options[0] if len(options) == 1 else {"anyOf": options}
    schema: dict[str, Any] = record
    if is_list:
        page = deepcopy(schemas["PageOf_RecordOut_"])
        page["title"] = f"{connector.name} records"
        page["properties"]["items"]["items"] = record
        page_name = component_name(connector, "records.page")
        schemas[page_name] = page
        schema = {"$ref": SCHEMAS + page_name}
        operation["parameters"] += _record_parameters(connector, schemas)
    operation["responses"]["200"]["content"]["application/json"]["schema"] = schema


def _store_parameters(sort: dict[str, Any]) -> list[dict[str, Any]]:
    """Describe what every record list takes, whatever the connector declares."""

    return [
        _query(
            "sort",
            {"type": "string", **sort, "examples": ["-updated_at"]},
            "The field to order by. A leading `-` means descending. Without it the order is newest `updated_at`"
            " first, or oldest first when `changed_since` is sent. A field works only for a resource that has it.",
        ),
        _query(
            "changed_since",
            {"type": "string", "format": "date-time", "examples": ["2026-01-02T03:04:05Z"]},
            "Return every record added, changed or deleted at or after this time, oldest first. It must have a"
            " time zone. A deleted record has `deleted_at` set and `data` null.",
        ),
        _query(
            "include_deleted",
            {"type": "boolean", "default": False, "examples": [True]},
            "Also return records that were deleted at the provider.",
        ),
    ]


def _any_record_parameters() -> list[dict[str, Any]]:
    """Describe the record list that serves every connector, so its field names are not known here."""

    source = "`GET /api/integrations/{integration_id}/resources`"
    operators = "; ".join(
        f"{field_type}: {', '.join(f'`{name}`' for name in sorted(names - {'eq'}))}"
        for field_type, names in OPERATORS_FOR_TYPE.items()
    )
    filters = _query(
        "filters",
        {
            "type": "object",
            "additionalProperties": {"type": "string"},
            "examples": [{"subject[contains]": "Invoice"}],
        },
        "Do not send a parameter called `filters`. Send one parameter for each filter: `field=value`, or"
        f" `field[operator]=value`, such as `subject[contains]=Invoice`. The fields and their types are in"
        f" `filterable_fields` of {source}. Operators by type: {operators}. `in` takes values separated by commas."
        " For a `string list` use only `[contains]`, and do not sort by it.",
    )
    return [
        *_store_parameters({}),
        _query(
            "fields",
            {"type": "string", "examples": ["id,subject"]},
            f"Return only these keys inside `data`, separated by commas. The known keys are in `fields` of {source}.",
        ),
        _query(
            "q",
            {"type": "string", "minLength": 1, "examples": ["invoice"]},
            "Words to search for. A record must have all of them. It works only for a resource that is"
            f" `searchable` in {source}.",
        ),
        {**filters, "style": "form", "explode": True},
    ]


def _record_parameters(connector: LoadedConnector, schemas: dict[str, Any]) -> list[dict[str, Any]]:
    fields: dict[str, tuple[str, list[str]]] = {}
    keys: list[str] = []
    searchable: list[str] = []
    for resource in connector.resource_types:
        for item in resource.filterable_fields:
            fields.setdefault(item.path, (item.type, []))[1].append(resource.name)
        keys += [key for key in resource.schema.get("properties", {}) if key not in keys]
        if resource.searchable_fields:
            searchable.append(f"`{resource.name}` ({', '.join(resource.searchable_fields)})")

    # Lists are described only with "contains": equality and sorting do not work on them.
    sortable = [path for path, (field_type, _) in fields.items() if field_type != "string list"]
    sorts = [name for field in (*STORE_SORTS, *sortable) for name in (field, f"-{field}")]
    parameters = _store_parameters({"enum": sorts})
    if keys:
        text = f"Return only these keys inside `data`, separated by commas. Known keys: {', '.join(keys)}."
        parameters.append(_query("fields", {"type": "string", "examples": [",".join(keys[:2])]}, text))
    if searchable:
        text = f"Words to search for. A record must have all of them. Searched fields: {'; '.join(searchable)}."
        parameters.append(_query("q", {"type": "string", "minLength": 1, "examples": ["invoice"]}, text))
    for path, (field_type, resources) in fields.items():
        example = _filter_example(connector, resources[0], path, field_type, schemas)
        schema = {**FILTER_TYPES[field_type], "examples": [example]}
        names = ", ".join(f"`{name}`" for name in resources)
        if field_type == "string list":
            text = f"Return only records of {names} whose list `{path}` has this value."
            parameters.append(_query(f"{path}[contains]", schema, text))
            continue
        operators = OPERATORS_FOR_TYPE[field_type] - {"eq"}
        others = [f"`{path}[{name}]`" for name in sorted(operators)]
        text = (
            f"Return only records of {names} whose `{path}`"
            f" ({field_type}) equals this value. Other operators are written in the name: {', '.join(others)}."
            + (" `in` takes values separated by commas." if "in" in operators else "")
        )
        parameters.append(_query(path, schema, text))
    return parameters


def _query(name: str, schema: dict[str, Any], description: str) -> dict[str, Any]:
    return {"name": name, "in": "query", "required": False, "description": description, "schema": schema}


def _filter_example(
    connector: LoadedConnector, resource: str, path: str, field_type: str, schemas: dict[str, Any]
) -> Any:
    """Use the example of the declared field, so that filter and record fit together."""

    try:
        value = compose_example(schemas[component_name(connector, f"{resource}.data")], schemas)
        for part in path.removeprefix("$").removeprefix(".").split("."):
            value = value[part]
        return value[0] if field_type == "string list" else value
    except (_NoExample, KeyError, IndexError, TypeError):
        return FILTER_EXAMPLES[field_type]
