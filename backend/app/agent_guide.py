"""Markdown guides for agents, generated from the OpenAPI document.

``/llms.txt`` is the short page with links. ``/docs/agents.md`` is the full one.
Both are built from ``/openapi.json`` so a new endpoint appears with no other change.
A connector adds workflows as steps that name OpenAPI operation ids.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from fastapi import FastAPI
from starlette.responses import PlainTextResponse

from app.auth.middleware import MCP_PATH
from app.connectors.base import Workflow
from app.connectors.registry import LoadedConnector, enabled_connectors
from app.errors import ERROR_CODES
from app.mcp_server.tools import TOOLS
from app.settings import load_settings

MARKDOWN = "text/markdown; charset=utf-8"
METHODS = ("get", "post", "put", "patch", "delete")
FULL_PATH = "/docs/agents.md"
SHORT_PATH = "/llms.txt"


def install_agent_guide(app: FastAPI) -> None:
    """Serve the short and full agent guides. Both are public markdown."""

    @app.get(SHORT_PATH, include_in_schema=False)
    def llms_txt() -> PlainTextResponse:
        return PlainTextResponse(render_guide(app, full=False), media_type=MARKDOWN)

    @app.get(FULL_PATH, include_in_schema=False)
    def agents_md() -> PlainTextResponse:
        return PlainTextResponse(render_guide(app, full=True), media_type=MARKDOWN)


def render_guide(app: FastAPI, *, full: bool) -> str:
    """Build one guide from the current OpenAPI document and the enabled connectors."""

    document = app.openapi()
    public_url = load_settings().PUBLIC_URL.rstrip("/")
    connectors = enabled_connectors()
    by_id = _operations_by_id(document)
    parts = [
        _title(full, public_url),
        _authentication(full),
        _concepts(full),
        _mcp(public_url, full),
        _finding_ids(connectors, full),
        _catalogue(document, full),
        _workflows(connectors, by_id, full),
        _errors(document, full),
        _pagination(document, full),
        _idempotency(document, full),
        _limits(document, full),
    ]
    return "\n".join(part.rstrip() + "\n" for part in parts)


def workflow_problems(
    document: dict[str, Any],
    extra: Sequence[tuple[str, Workflow]] | None = None,
) -> list[str]:
    """Name every workflow step whose operation id is missing from the OpenAPI document."""

    known = set(_operations_by_id(document))
    declared: list[tuple[str, Workflow]] = [
        (connector.slug, workflow) for connector in enabled_connectors() for workflow in connector.workflows
    ]
    if extra:
        declared.extend(extra)
    problems: list[str] = []
    for slug, workflow in declared:
        for step in workflow.steps:
            if step.operation_id not in known:
                problems.append(
                    f"{slug} workflow {workflow.name!r} names operation {step.operation_id!r},"
                    " which is not in the OpenAPI document"
                )
    return problems


def _title(full: bool, public_url: str) -> str:
    if full:
        return (
            "# Universal Connectors agent guide\n\n"
            "This page is generated from [`/openapi.json`](/openapi.json), so it stays in step with the API."
            f" Call this install at `{public_url}` (`PUBLIC_URL`).\n\n"
            "The short version is [`/llms.txt`](/llms.txt)."
            " The interactive descriptions are [`/docs`](/docs) and [`/redoc`](/redoc).\n"
        )
    return (
        "# Universal Connectors\n\n"
        "> How an agent uses this API. Read the full guide at"
        f" [`{FULL_PATH}`]({FULL_PATH}).\n\n"
        f"- Full guide: [`{FULL_PATH}`]({FULL_PATH})\n"
        "- OpenAPI: [`/openapi.json`](/openapi.json)\n"
        "- Swagger UI: [`/docs`](/docs)\n"
        "- ReDoc: [`/redoc`](/redoc)\n"
        f"- Base URL: `{public_url}` (`PUBLIC_URL`)\n"
    )


def _authentication(full: bool) -> str:
    lines = [
        "## Authentication\n",
        "Send an API key as `Authorization: Bearer <key>` or `X-API-Key: <key>`."
        " `Authorization: Bearer` wins if both are sent.",
        "A signed-in browser uses the `uc_session` cookie on `/api` only, and sends `X-CSRF-Token` with every write.",
        "Connector paths `/{slug}-integration/` accept a key only. A web session does not open them.",
        "An admin creates API keys in the web app. Those routes refuse an API key.",
        "Public calls, with no key and no session: `GET /api/health`, `GET /api/auth/session`,"
        " `POST /api/auth/sign-in`, `POST /api/auth/setup`,"
        " `POST /api/auth/invite`, `POST /api/auth/accept-invite`, and `GET /api/oauth/callback`.",
    ]
    if full:
        lines.append(
            "Each operation in `/openapi.json` says whether it is public, needs a session, or needs a key,"
            " and which permission and reach that key must have."
        )
    return "\n".join(lines) + "\n"


def _mcp(public_url: str, full: bool) -> str:
    lines = [
        "## MCP\n",
        f"An agent that speaks the Model Context Protocol can connect to `{public_url}{MCP_PATH}`"
        " (Streamable HTTP) and use these read tools instead of the HTTP calls below. It sends the same API key,"
        " which needs `read`. A web session does not open it.\n",
        *(f"- `{tool.name}`: {tool.description if full else tool.title + '.'}" for tool in TOOLS.values()),
    ]
    if full:
        lines += [
            "",
            "For example, with Claude Code:\n",
            "```bash",
            f"claude mcp add --transport http universal-connectors {public_url}{MCP_PATH}"
            ' --header "Authorization: Bearer YOUR_API_KEY"',
            "```",
            "",
            "A refused call is a tool result with `isError` and the same error object as the HTTP API. There are no"
            " tools that write: use the HTTP API for that.",
        ]
    return "\n".join(lines) + "\n"


def _concepts(full: bool) -> str:
    lines = [
        "## Concepts\n",
        "- **Connector.** A package that talks to one provider. Its `slug` starts its paths:"
        " `/{slug}-integration/{integration_id}/`.",
        "- **Integration.** One connected account of a connector. Its `id` is the `{integration_id}` in those paths.",
        "- **Record.** One item copied from the provider and stored here. Apps read records; they do not call the"
        " provider for a list.",
        "- **Scope.** What an API key may do. Permissions are `read`, `write` and `manage`, and they do not include"
        " each other. Reach is `all` integrations, one connector slug, or a list of integration ids.",
    ]
    if full:
        lines.append(
            "A web session is not limited by scopes. Permissions on a key are independent:"
            " a key with only `manage` cannot read."
        )
    return "\n".join(lines) + "\n"


def _finding_ids(connectors: list[LoadedConnector], full: bool) -> str:
    lines = [
        "## Finding integration ids\n",
        "1. Call `GET /api/connectors` to see what can be connected.",
        "2. Call `GET /api/integrations` and keep the `id` of an integration whose `status` is `active`.",
        "3. Put that id in `{integration_id}` on `/api/integrations/{integration_id}/...` or"
        " `/{slug}-integration/{integration_id}/...`.",
        "`GET /api/integrations` accepts the filters `connector` and `status`.",
        "",
        "Enabled connectors on this install:",
    ]
    if connectors:
        for connector in sorted(connectors, key=lambda item: (item.name, item.slug)):
            lines.append(f"- {connector.name} (`{connector.slug}`): {connector.description}")
    else:
        lines.append("- None.")
    if full:
        lines.append(
            "A key limited to some ids or to one connector slug sees only those integrations."
            " An unknown id is `integration_not_found`."
        )
    return "\n".join(lines) + "\n"


def _catalogue(document: dict[str, Any], full: bool) -> str:
    lines = ["## Endpoint catalogue\n", "Every operation in `/openapi.json` is listed here.\n"]
    grouped: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}
    for method, path, operation in _operations(document):
        tag = str((operation.get("tags") or ["Other"])[0])
        grouped.setdefault(tag, []).append((method, path, operation))
    for tag, items in grouped.items():
        lines.append(f"### {tag}\n")
        for method, path, operation in items:
            operation_id = str(operation.get("operationId") or "")
            summary = str(operation.get("summary") or "")
            lines.append(f"- `{method} {path}` — {summary} (`{operation_id}`)")
            if full:
                description = str(operation.get("description") or "").strip()
                if description:
                    first = description.split("\n\n", 1)[0].replace("\n", " ")
                    lines.append(f"  {first}")
        lines.append("")
    return "\n".join(lines)


def _workflows(
    connectors: list[LoadedConnector],
    by_id: dict[str, tuple[str, str, dict[str, Any]]],
    full: bool,
) -> str:
    lines = [
        "## Workflows\n",
        "Each connector adds workflows as steps that name OpenAPI operation ids.\n",
    ]
    listed = False
    for connector in sorted(connectors, key=lambda item: (item.name, item.slug)):
        for workflow in connector.workflows:
            listed = True
            lines.append(f"### {connector.name}: {workflow.name}\n")
            if workflow.description:
                lines.append(workflow.description + "\n")
            for index, step in enumerate(workflow.steps, start=1):
                found = by_id.get(step.operation_id)
                if found is None:
                    call = f"`{step.operation_id}`"
                else:
                    method, path, operation = found
                    summary = str(operation.get("summary") or "")
                    call = f"`{step.operation_id}` — `{method} {path}`"
                    if full and summary:
                        call += f" ({summary})"
                instruction = step.instruction.strip() if full else ""
                lines.append(f"{index}. {call}" + (f". {instruction}" if instruction else ""))
            lines.append("")
    if not listed:
        lines.append("No connector on this install has declared a workflow yet.\n")
    elif not full:
        lines.append(f"The full steps are in [`{FULL_PATH}`]({FULL_PATH}).\n")
    return "\n".join(lines)


def _errors(document: dict[str, Any], full: bool) -> str:
    lines = [
        "## Errors\n",
        'Every error has the body `{"error": {code, message, hint, details, request_id}}`.',
        "Decide by `code`, and do what `hint` says. Each operation lists the codes it can return.",
        "Every response has an `X-Request-Id` header.\n",
    ]
    codes = _error_codes(document)
    if full:
        for code, info in codes:
            status = f" ({info['status']})" if info["status"] else ""
            lines.append(f"- `{code}`{status}: {info['message']} {info['hint']}".rstrip())
        lines.append("")
    else:
        lines.append(f"The codes, with when each happens, are in [`{FULL_PATH}`]({FULL_PATH}) and in `/openapi.json`.\n")
    return "\n".join(lines)


def _pagination(document: dict[str, Any], full: bool) -> str:
    limit = _parameter_schema(document, "limit")
    minimum = limit.get("minimum", 1)
    maximum = limit.get("maximum", 500)
    default = limit.get("default", 50)
    lines = [
        "## Pagination\n",
        'A list returns `{"items": [...], "next_cursor": ...}`. Send `next_cursor` back as `cursor`,'
        " with the same filters, until it is `null`.",
        f"`limit` is the page size, {minimum} to {maximum}. The default is {default}.",
    ]
    if full:
        lines.append("A limit out of range is `invalid_limit`. A cursor this list did not return is `invalid_cursor`.")
    return "\n".join(lines) + "\n"


def _idempotency(document: dict[str, Any], full: bool) -> str:
    accepting = [
        f"`{method} {path}`"
        for method, path, operation in _operations(document)
        if _has_parameter(operation, "Idempotency-Key")
    ]
    lines = [
        "## Idempotency\n",
        "Where an operation accepts `Idempotency-Key`, send a new unique value for each piece of work,"
        " and the same value when you retry it.",
        "The same caller, method, path, key and body get the first answer, and the work runs once.",
        "A different body with the same key is `idempotency_key_reused`."
        " A retry while the first call is still running is `idempotency_in_progress`.",
    ]
    if accepting:
        lines.append("These operations accept the header: " + ", ".join(accepting) + ".")
    if full:
        lines.append(
            "The header is optional. A write without it runs every time."
            " An answer that says the work did not run and may be tried again is not stored:"
            " status 500 or higher, `rate_limited`, `integration_disconnected`,"
            " `integration_paused`, `integration_not_ready` and `provider_scope_missing`."
            " A `conflict` answer stays stored, because the work may already have run."
        )
    return "\n".join(lines) + "\n"


def _limits(document: dict[str, Any], full: bool) -> str:
    limit = _parameter_schema(document, "limit")
    idem = _parameter_schema(document, "Idempotency-Key")
    minimum = limit.get("minimum", 1)
    maximum = limit.get("maximum", 500)
    key_max = idem.get("maxLength", 255)
    lines = [
        "## Limits\n",
        f"- List `limit`: {minimum} to {maximum}.",
        f"- `Idempotency-Key`: 1 to {key_max} characters.",
        "- `X-Request-Id`: at most 128 letters, digits, `.`, `_`, `:` or `-`.",
    ]
    if full:
        lines.append("- Stored `Idempotency-Key` answers are kept for 24 hours.")
        lines.append("- Times are ISO 8601 with a time zone. Ids are UUIDs unless a field says otherwise.")
    return "\n".join(lines) + "\n"


def _operations(document: dict[str, Any]) -> Iterable[tuple[str, str, dict[str, Any]]]:
    for path, item in document.get("paths", {}).items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method in METHODS and isinstance(operation, dict):
                yield method.upper(), str(path), operation


def _operations_by_id(document: dict[str, Any]) -> dict[str, tuple[str, str, dict[str, Any]]]:
    found: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for method, path, operation in _operations(document):
        operation_id = operation.get("operationId")
        if isinstance(operation_id, str) and operation_id:
            found[operation_id] = (method, path, operation)
    return found


def _has_parameter(operation: dict[str, Any], name: str) -> bool:
    return any(parameter.get("name") == name for parameter in operation.get("parameters") or [])


def _parameter_schema(document: dict[str, Any], name: str) -> dict[str, Any]:
    for _method, _path, operation in _operations(document):
        for parameter in operation.get("parameters") or []:
            if parameter.get("name") == name and isinstance(parameter.get("schema"), dict):
                schema: dict[str, Any] = parameter["schema"]
                return schema
    return {}


def _error_codes(document: dict[str, Any]) -> list[tuple[str, dict[str, str]]]:
    found: dict[str, dict[str, str]] = {}
    for _method, _path, operation in _operations(document):
        for status, response in (operation.get("responses") or {}).items():
            content = ((response or {}).get("content") or {}).get("application/json") or {}
            for code, example in (content.get("examples") or {}).items():
                value = (example or {}).get("value") or {}
                error = value.get("error") if isinstance(value, dict) else None
                if not isinstance(error, dict) or code in found:
                    continue
                found[str(code)] = {
                    "status": str(status),
                    "message": str(error.get("message") or ""),
                    "hint": str(error.get("hint") or ""),
                }
    for code in _error_code_enum(document):
        if code in found:
            continue
        known = ERROR_CODES.get(code)
        found[code] = {
            "status": str(known.status) if known is not None else "",
            "message": known.message if known is not None else "",
            "hint": known.hint if known is not None else "See `/openapi.json`.",
        }
    return sorted(found.items())


def _error_code_enum(document: dict[str, Any]) -> list[str]:
    schemas = (document.get("components") or {}).get("schemas") or {}
    detail = schemas.get("ErrorDetail") if isinstance(schemas, dict) else None
    properties = detail.get("properties") if isinstance(detail, dict) else None
    code = properties.get("code") if isinstance(properties, dict) else None
    enum = code.get("enum") if isinstance(code, dict) else None
    if not isinstance(enum, list):
        return []
    return [str(item) for item in enum if isinstance(item, str) and item]
