"""Find what the API description leaves out. Each gap names the route and the field."""

from __future__ import annotations

import ast
import builtins
import importlib
import inspect
import textwrap
from collections.abc import Callable, Iterator
from types import FunctionType, ModuleType
from typing import Any

from fastapi.routing import RouteContext
from jsonschema import Draft202012Validator, FormatChecker
from starlette.exceptions import HTTPException

from app.errors import _CODE_FOR_STATUS, ERROR_CODES, ApiError
from app.openapi import _dependency_calls

SECTIONS = ("When to use it", "Side effects", "Access", "Idempotency", "Error codes")
TYPE_KEYS = {"type", "$ref", "anyOf", "oneOf", "allOf", "enum", "const"}
METHODS = {"get", "post", "put", "patch", "delete"}
PROJECT_MODULES = ("app.", "fakes.", "test_")
# load_registry runs at start. A handler reaches it by name only, because the registry loads itself when needed.
# ensure_fresh_token raises only for OAuth connectors, and app.openapi lists its codes for those.
NOT_FOLLOWED = {"load_registry", "ensure_fresh_token"}


def operations(document: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for path, item in document["paths"].items():
        for method, operation in item.items():
            if method in METHODS:
                yield f"{method.upper()} {path}", operation


def documentation_gaps(document: dict[str, Any]) -> list[str]:
    gaps: list[str] = []
    for name, operation in operations(document):
        gaps += [f"{name}: {problem}" for problem in _operation_gaps(operation, document)]
    return gaps


def _operation_gaps(operation: dict[str, Any], document: dict[str, Any]) -> Iterator[str]:
    if not operation.get("summary"):
        yield "no summary"
    description = operation.get("description") or ""
    if not description or description.startswith("**"):
        yield "the description does not say what it does"
    for section in SECTIONS:
        if f"**{section}:** " not in description:
            yield f"the description has no section {section!r}"

    for parameter in operation.get("parameters", []):
        name = f"parameter {parameter['name']}"
        schema = parameter.get("schema") or {}
        yield from _field_gaps(name, {**schema, "description": parameter.get("description")}, document)
        yield from _invalid_examples(name, schema, schema.get("examples", []), document)

    body = operation.get("requestBody")
    if body is not None:
        yield from _content_gaps("request body", body, document)

    codes: set[str] = set()
    for status, response in operation["responses"].items():
        name = f"response {status}"
        if not response.get("description"):
            yield f"{name} has no description"
        if not response.get("content"):
            yield f"{name} has no content"
        yield from _content_gaps(name, response, document)
        if status != "default":
            codes |= response_codes(response)
    if not any(status.startswith("2") for status in operation["responses"]):
        yield "no successful response"
    if not codes:
        yield "no error code"
    for code in sorted(codes):
        if f"`{code}`" not in description:
            yield f"the description does not name the error code {code}"


def response_codes(response: dict[str, Any]) -> set[str]:
    examples = response.get("content", {}).get("application/json", {}).get("examples", {})
    return {code for code in examples if code in ERROR_CODES}


def _content_gaps(name: str, holder: dict[str, Any], document: dict[str, Any]) -> Iterator[str]:
    for media in (holder.get("content") or {}).values():
        schema = media.get("schema") or {}
        if not TYPE_KEYS & schema.keys():
            yield f"{name} has no schema"
        yield from _schema_gaps(f"{name} field ", schema, document, ())
        examples = [item["value"] for item in (media.get("examples") or {}).values()]
        if not examples:
            yield f"{name} has no full example"
        yield from _invalid_examples(name, schema, examples, document)


def _schema_gaps(
    prefix: str, schema: dict[str, Any], document: dict[str, Any], seen: tuple[str, ...]
) -> Iterator[str]:
    """Check every field below a schema."""

    reference = schema.get("$ref")
    if reference is not None:
        if reference not in seen:
            yield from _schema_gaps(prefix, _resolve(reference, document), document, (*seen, reference))
        return
    for field, field_schema in (schema.get("properties") or {}).items():
        yield from _field_gaps(f"{prefix}{field}", field_schema, document)
        yield from _schema_gaps(f"{prefix}{field}.", field_schema, document, seen)
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        for option in schema.get(key, []):
            yield from _schema_gaps(prefix, option, document, seen)
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            yield from _schema_gaps(f"{prefix}[].", schema[key], document, seen)


def _field_gaps(name: str, schema: dict[str, Any], document: dict[str, Any]) -> Iterator[str]:
    if not schema.get("description"):
        yield f"{name} has no description"
    if not TYPE_KEYS & schema.keys():
        yield f"{name} has no type"
    if not schema.get("examples"):
        yield f"{name} has no example"
    else:
        yield from _invalid_examples(name, schema, schema["examples"], document)


def _resolve(reference: str, document: dict[str, Any]) -> dict[str, Any]:
    target: Any = document
    for part in reference.removeprefix("#/").split("/"):
        target = target[part.replace("~1", "/").replace("~0", "~")]
    assert isinstance(target, dict)
    return target


def schema_problems(schema: dict[str, Any], value: Any, document: dict[str, Any]) -> list[str]:
    validator = Draft202012Validator(
        {**schema, "components": document["components"]}, format_checker=FormatChecker()
    )
    return [f"{error.json_path}: {error.message}" for error in validator.iter_errors(value)]


def _invalid_examples(
    name: str, schema: dict[str, Any], examples: list[Any], document: dict[str, Any]
) -> Iterator[str]:
    schema = {key: value for key, value in schema.items() if key != "description"}
    for example in examples:
        for problem in schema_problems(schema, example, document):
            yield f"{name} has an example that does not fit its schema: {problem}"


def missing_error_codes(route: RouteContext, operation: dict[str, Any]) -> list[str]:
    """Return the codes that the handler or a dependency raises and the description does not list."""

    documented: set[str] = set()
    for response in operation["responses"].values():
        documented |= response_codes(response)
    raised = raised_codes(route.endpoint)
    for dependency in _dependency_calls(route.dependant):
        raised |= raised_codes(dependency)
    if operation["security"] and all("session" in option for option in operation["security"]):
        raised.discard("scope_missing")  # a session has every scope, and a key does not get this far
    if "-integration/" in str(route.path_format):
        raised.discard("connector_not_found")  # these paths exist only for an enabled connector
    return sorted(raised - documented)


def raised_codes(function: Any, seen: set[Any] | None = None) -> set[str]:
    """Follow the calls of a function through the project and collect the error codes it raises.

    It reads the source, so it finds codes given as text and calls made by name.
    """

    seen = set() if seen is None else seen
    function = inspect.unwrap(function)
    if not isinstance(function, FunctionType) or function in seen:
        return set()
    if not function.__module__.startswith(PROJECT_MODULES) or function.__name__ in NOT_FOLLOWED:
        return set()
    seen.add(function)
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    names = {**function.__globals__, **inspect.getclosurevars(function).nonlocals, **_local_imports(tree)}
    codes: set[str] = set()
    for call in _uncaught_calls(tree, names):
        target = _lookup(call.func, names)
        if inspect.isclass(target) and issubclass(target, ApiError):
            texts = {node.value for node in ast.walk(call.args[0]) if isinstance(node, ast.Constant)}
            codes |= {text for text in texts if text in ERROR_CODES}
        elif inspect.isclass(target) and issubclass(target, HTTPException):
            if call.args and isinstance(call.args[0], ast.Constant):
                status = call.args[0].value
                assert isinstance(status, int)
                codes.add(_CODE_FOR_STATUS.get(status, "internal_error" if status >= 500 else "invalid_request"))
        elif isinstance(target, FunctionType):
            codes |= raised_codes(target, seen)
    return codes


def _uncaught_calls(node: ast.AST, names: dict[str, Any]) -> Iterator[ast.Call]:
    if isinstance(node, ast.Call):
        yield node
    if isinstance(node, ast.Try) and _hides_errors(node, names):
        rest: list[ast.AST] = [*node.handlers, *node.orelse, *node.finalbody]
        for child in rest:
            yield from _uncaught_calls(child, names)
        return
    for child in ast.iter_child_nodes(node):
        yield from _uncaught_calls(child, names)


def _hides_errors(node: ast.Try, names: dict[str, Any]) -> bool:
    """True when the first handler that catches ApiError does not raise again."""

    for handler in node.handlers:
        caught = _lookup(handler.type, names) if handler.type is not None else BaseException
        if inspect.isclass(caught) and issubclass(ApiError, caught):
            return not any(isinstance(child, ast.Raise) for child in ast.walk(handler))
    return False


def _local_imports(tree: ast.AST) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            module = importlib.import_module(node.module)
            for alias in node.names:
                found[alias.asname or alias.name] = getattr(module, alias.name, None)
    return found


def _lookup(node: ast.AST, names: dict[str, Any]) -> Callable[..., Any] | Any | None:
    if isinstance(node, ast.Name):
        return names.get(node.id, vars(builtins).get(node.id))
    if isinstance(node, ast.Attribute):
        owner = _lookup(node.value, names)
        if isinstance(owner, ModuleType):
            return getattr(owner, node.attr, None)
    return None
