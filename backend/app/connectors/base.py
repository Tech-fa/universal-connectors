"""Declaration types and form-schema export for connectors."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from pydantic_core import PydanticUndefined

FIELD_TYPES = (
    "text",
    "secret",
    "textarea",
    "number",
    "boolean",
    "select",
    "multi-select",
    "date",
    "json-file",
)

ConnectionTest = Callable[[dict[str, Any]], dict[str, Any]]
JobHandler = Callable[[dict[str, Any]], dict[str, Any] | None]
OnDelete = Callable[[], None]

FILTERABLE_FIELD_TYPES = ("string", "number", "boolean", "datetime", "string list")
JSON_PATH = re.compile(r"^\$?(?:\.)?[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
RESOURCE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
JOB_KINDS = ("backfill", "incremental", "subscription_renewal")
SCHEDULE_PATTERN = re.compile(r"^(\d+)(s|m|h|d)$")
SCHEDULE_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


@dataclass(frozen=True)
class FilterableField:
    """JSON path and type a connector wants indexed for filters."""

    path: str
    type: str


@dataclass(frozen=True)
class ResourceType:
    """Declared data shape a connector stores."""

    name: str
    schema: dict[str, Any]
    filterable_fields: tuple[FilterableField, ...] = ()
    schema_version: int = 1
    searchable_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkflowStep:
    """One call in a connector workflow. ``operation_id`` is the OpenAPI operation id."""

    operation_id: str
    instruction: str = ""


@dataclass(frozen=True)
class Workflow:
    """A step-by-step task a connector adds to the agent guide."""

    name: str
    steps: tuple[WorkflowStep, ...]
    description: str = ""


@dataclass(frozen=True)
class ConnectorJob:
    """Named job handler owned by a connector.

    A job needs a schedule, a trigger, or both. ``kind`` is backfill, incremental,
    or subscription_renewal. ``resource`` names the stored resource the job syncs.
    """

    type: str
    handler: JobHandler
    kind: str = "incremental"
    resource: str | None = None
    schedule: str | int | None = None
    trigger: str | None = None


def parse_schedule(schedule: str | int | None) -> int | None:
    """Return a schedule interval in seconds, or None when the job has no schedule."""

    if schedule is None:
        return None
    if isinstance(schedule, bool) or not isinstance(schedule, (int, str)):
        raise ValueError("schedule must be a positive number of seconds or a duration such as 15m")
    if isinstance(schedule, int):
        if schedule <= 0:
            raise ValueError("schedule must be a positive number of seconds")
        return schedule
    match = SCHEDULE_PATTERN.fullmatch(schedule.strip())
    if match is None:
        raise ValueError("schedule must be a duration such as 30s, 15m, 1h or 1d")
    amount = int(match.group(1))
    if amount <= 0:
        raise ValueError("schedule must be a positive duration")
    return amount * SCHEDULE_UNITS[match.group(2)]


@dataclass(frozen=True)
class OAuthConfig:
    """OAuth 2.0 addresses and options declared by a connector."""

    authorize_url: str
    token_url: str
    revoke_url: str | None = None
    scopes: tuple[str, ...] = ()
    extra_params: dict[str, str] = dataclass_field(default_factory=dict)
    pkce: bool = True
    client_id_field: str = "client_id"
    client_secret_field: str = "client_secret"


def parse_oauth(value: Any) -> OAuthConfig | bool:
    """Return the connector OAuth declaration, True for a bare flag, or False."""

    if value in (None, False):
        return False
    if value is True:
        return True
    if isinstance(value, OAuthConfig):
        return value
    if isinstance(value, dict):
        scopes = value.get("scopes") or ()
        extra = value.get("extra_params") or {}
        return OAuthConfig(
            authorize_url=str(value["authorize_url"]),
            token_url=str(value["token_url"]),
            revoke_url=str(value["revoke_url"]) if value.get("revoke_url") else None,
            scopes=tuple(str(item) for item in scopes),
            extra_params={str(key): str(item) for key, item in extra.items()},
            pkce=bool(value.get("pkce", True)),
            client_id_field=str(value.get("client_id_field") or "client_id"),
            client_secret_field=str(value.get("client_secret_field") or "client_secret"),
        )
    raise ValueError("oauth declaration is invalid")


def ui_field(
    *,
    label: str,
    help: str,
    field_type: str,
    required: bool = True,
    default: Any = PydanticUndefined,
    secret: bool = False,
    step: str | None = None,
    pattern: str | None = None,
    min_length: int | None = None,
    max_length: int | None = None,
    minimum: float | None = None,
    maximum: float | None = None,
    options: Sequence[str] | None = None,
) -> Any:
    """Pydantic Field with JSON Schema ``x-ui`` hints."""

    if field_type not in FIELD_TYPES:
        raise ValueError(f"Unsupported field type: {field_type}")

    is_secret = secret or field_type == "secret"
    hints: dict[str, Any] = {
        "label": label,
        "help": help,
        "type": field_type,
        "required": required,
        "secret": is_secret,
    }
    if default is not PydanticUndefined:
        hints["default"] = default
    elif not required:
        hints["default"] = None
    if step is not None:
        hints["step"] = step
    if pattern is not None:
        hints["pattern"] = pattern
    minimum_value = min_length if min_length is not None else minimum
    maximum_value = max_length if max_length is not None else maximum
    if minimum_value is not None:
        hints["min"] = minimum_value
    if maximum_value is not None:
        hints["max"] = maximum_value
    if options is not None:
        hints["options"] = list(options)

    field_kwargs: dict[str, Any] = {
        "json_schema_extra": {"x-ui": hints},
        "title": label,
        "description": help,
    }
    if pattern is not None:
        field_kwargs["pattern"] = pattern
    if min_length is not None:
        field_kwargs["min_length"] = min_length
    if max_length is not None:
        field_kwargs["max_length"] = max_length
    if minimum is not None:
        field_kwargs["ge"] = minimum
    if maximum is not None:
        field_kwargs["le"] = maximum

    if required and default is PydanticUndefined:
        return Field(**field_kwargs)
    if default is PydanticUndefined:
        return Field(default=None, **field_kwargs)
    if isinstance(default, list):
        return Field(default_factory=lambda: list(default), **field_kwargs)
    return Field(default=default, **field_kwargs)


def export_form_schema(form: type[BaseModel]) -> dict[str, Any]:
    """Export a connector form as JSON Schema with ``x-ui`` hints."""

    schema = form.model_json_schema()
    schema_extra = form.model_config.get("json_schema_extra") if hasattr(form, "model_config") else None
    if isinstance(schema_extra, dict) and "x-ui" in schema_extra and "x-ui" not in schema:
        schema["x-ui"] = schema_extra["x-ui"]
    properties = schema.setdefault("properties", {})
    required_fields = set(schema.get("required") or [])
    for field_name, field_schema in properties.items():
        hints = dict(field_schema.get("x-ui") or {})
        if "required" not in hints:
            hints["required"] = field_name in required_fields
        if "default" not in hints and "default" in field_schema:
            hints["default"] = field_schema["default"]
        if hints.get("type") == "secret":
            hints["secret"] = True
        field_schema["x-ui"] = hints
    return schema


def declaration_problems(module: Any) -> list[str]:
    """Return human-readable problems for a connector module declaration."""

    problems: list[str] = []
    slug = getattr(module, "slug", None)
    if not isinstance(slug, str) or not slug.strip():
        problems.append("slug is missing")
    elif not _valid_slug(slug):
        problems.append("slug is invalid")

    for attribute in ("name", "description", "icon"):
        value = getattr(module, attribute, None)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{attribute} is missing")

    form = getattr(module, "form", None)
    if not isinstance(form, type) or not issubclass(form, BaseModel):
        problems.append("form schema is missing")
    else:
        try:
            schema = export_form_schema(form)
        except Exception as exc:  # noqa: BLE001 - declaration check must stay up
            problems.append(f"form schema is invalid: {exc}")
        else:
            problems.extend(_form_problems(schema))

    resource_types = getattr(module, "resource_types", None)
    if not resource_types:
        problems.append("resource types are missing")
    else:
        for item in resource_types:
            item_problems = _resource_type_problems(item)
            if item_problems:
                problems.extend(item_problems)
                break

    router = getattr(module, "router", None)
    if not isinstance(router, APIRouter):
        problems.append("router is missing")

    jobs = getattr(module, "jobs", None)
    resource_names = {
        item.name
        for item in (resource_types or [])
        if isinstance(item, ResourceType) and item.name
    }
    if jobs is None:
        problems.append("jobs are missing")
    else:
        for job in jobs:
            if not isinstance(job, ConnectorJob) or not job.type or not callable(job.handler):
                problems.append("jobs are invalid")
                break
            if job.kind not in JOB_KINDS:
                problems.append("jobs are invalid")
                break
            if job.schedule is None and not job.trigger:
                problems.append("jobs need a schedule or a trigger")
                break
            try:
                parse_schedule(job.schedule)
            except ValueError:
                problems.append("jobs are invalid")
                break
            if job.resource is not None and job.resource not in resource_names:
                problems.append("jobs are invalid")
                break

    connection_test = getattr(module, "connection_test", None)
    if not callable(connection_test):
        problems.append("connection test is missing")

    on_delete = getattr(module, "on_delete", None)
    if on_delete is not None and not callable(on_delete):
        problems.append("on_delete is invalid")

    for hook_name in ("on_pause", "on_resume", "start", "stop"):
        hook = getattr(module, hook_name, None)
        if hook is not None and not callable(hook):
            problems.append(f"{hook_name} is invalid")


    try:
        parse_workflows(getattr(module, "workflows", None))
    except Exception:  # noqa: BLE001 - declaration check must stay up
        problems.append("workflows are invalid")

    oauth = getattr(module, "oauth", False)
    if oauth not in (None, False, True):
        try:
            parsed = parse_oauth(oauth)
        except Exception:  # noqa: BLE001 - declaration check must stay up
            problems.append("oauth declaration is invalid")
        else:
            if isinstance(parsed, OAuthConfig) and (not parsed.authorize_url or not parsed.token_url):
                problems.append("oauth declaration is invalid")

    return problems


def parse_workflows(value: Any) -> list[Workflow]:
    """Return the workflows a connector declares, or an empty list when it declares none."""

    if value in (None, (), []):
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("workflows must be a list")
    parsed: list[Workflow] = []
    for item in value:
        parsed.append(_parse_workflow(item))
    return parsed


def _parse_workflow(item: Any) -> Workflow:
    if isinstance(item, Workflow):
        workflow = item
    elif isinstance(item, dict):
        steps = item.get("steps")
        if not isinstance(steps, (list, tuple)):
            raise ValueError("workflow steps are invalid")
        workflow = Workflow(
            name=str(item.get("name") or ""),
            description=str(item.get("description") or ""),
            steps=tuple(_parse_workflow_step(step) for step in steps),
        )
    else:
        raise ValueError("workflow is invalid")
    if not workflow.name.strip() or not workflow.steps:
        raise ValueError("workflow is invalid")
    for step in workflow.steps:
        if not isinstance(step, WorkflowStep) or not step.operation_id.strip():
            raise ValueError("workflow step is invalid")
    return workflow


def _parse_workflow_step(item: Any) -> WorkflowStep:
    if isinstance(item, WorkflowStep):
        return item
    if isinstance(item, dict) and item.get("operation_id"):
        return WorkflowStep(
            operation_id=str(item["operation_id"]),
            instruction=str(item.get("instruction") or ""),
        )
    if isinstance(item, str) and item.strip():
        return WorkflowStep(operation_id=item.strip())
    raise ValueError("workflow step is invalid")


def _resource_type_problems(item: Any) -> list[str]:
    if not isinstance(item, ResourceType) or not item.name:
        return ["resource types are invalid"]
    if RESOURCE_NAME.fullmatch(item.name) is None:
        return ["resource types are invalid"]
    if not isinstance(item.schema, dict) or not item.schema:
        return ["resource types are invalid"]
    if not _json_schema_is_valid(item.schema):
        return ["resource types are invalid"]
    if not isinstance(item.schema_version, int) or item.schema_version < 1:
        return ["resource types are invalid"]
    for field in item.filterable_fields:
        if not isinstance(field, FilterableField):
            return ["resource types are invalid"]
        if field.type not in FILTERABLE_FIELD_TYPES:
            return ["resource types are invalid"]
        if not isinstance(field.path, str) or JSON_PATH.fullmatch(field.path) is None:
            return ["resource types are invalid"]
    if not isinstance(item.searchable_fields, tuple):
        return ["resource types are invalid"]
    for path in item.searchable_fields:
        if not isinstance(path, str) or JSON_PATH.fullmatch(path) is None:
            return ["resource types are invalid"]
    return []


def _json_schema_is_valid(schema: dict[str, Any]) -> bool:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError

    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return False
    return True


def _valid_slug(slug: str) -> bool:
    """Slugs become URL segments: lowercase ASCII words joined by single hyphens."""

    return re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", slug) is not None


def _form_problems(schema: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    properties = schema.get("properties") or {}
    if not properties:
        problems.append("form schema has no fields")
        return problems
    form_hints = schema.get("x-ui")
    steps = form_hints.get("steps") if isinstance(form_hints, dict) else None
    step_ids = {step.get("id") for step in steps or []}
    for field_name, field_schema in properties.items():
        hints = field_schema.get("x-ui")
        if not isinstance(hints, dict):
            problems.append(f"form field {field_name} is missing x-ui hints")
            continue
        label = hints.get("label")
        if not isinstance(label, str) or not label.strip():
            problems.append(f"form field {field_name} is missing a label")
        field_type = hints.get("type")
        if field_type not in FIELD_TYPES:
            problems.append(f"form field {field_name} has an unsupported type")
        if field_type == "secret" and hints.get("secret") is not True:
            problems.append(f"form field {field_name} must set secret true")
        if hints.get("step") and hints["step"] not in step_ids:
            problems.append(f"form field {field_name} uses an unknown step")
    return problems
