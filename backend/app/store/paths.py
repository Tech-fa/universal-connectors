"""Turn declared JSON paths into safe Postgres expressions."""

from __future__ import annotations

import hashlib
import re

from app.connectors.base import FILTERABLE_FIELD_TYPES, JSON_PATH, RESOURCE_NAME

INDEX_PREFIX = "rec_"
PATH_SEGMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def normalize_path(path: str) -> tuple[str, ...]:
    if JSON_PATH.fullmatch(path) is None:
        raise ValueError(f"Invalid JSON path: {path}")
    trimmed = path[1:] if path.startswith("$") else path
    if trimmed.startswith("."):
        trimmed = trimmed[1:]
    parts = tuple(trimmed.split("."))
    if not parts or any(PATH_SEGMENT.fullmatch(part) is None for part in parts):
        raise ValueError(f"Invalid JSON path: {path}")
    return parts


def index_name(slug: str, resource: str, field: str) -> str:
    digest = hashlib.sha256(f"{slug}\0{resource}\0{field}".encode()).hexdigest()[:32]
    return f"{INDEX_PREFIX}{digest}"


def _json_text(parts: tuple[str, ...]) -> str:
    if len(parts) == 1:
        return f"(data->>'{parts[0]}')"
    joined = ",".join(parts)
    return f"(data#>>'{{{joined}}}')"


def _json_value(parts: tuple[str, ...]) -> str:
    if len(parts) == 1:
        return f"(data->'{parts[0]}')"
    joined = ",".join(parts)
    return f"(data#>'{{{joined}}}')"


def field_expression(path: str, field_type: str) -> str:
    if field_type not in FILTERABLE_FIELD_TYPES:
        raise ValueError(f"Unsupported filterable field type: {field_type}")
    parts = normalize_path(path)
    if field_type == "string list":
        return _json_value(parts)
    text = _json_text(parts)
    if field_type == "string":
        return text
    if field_type == "number":
        return f"({text}::numeric)"
    if field_type == "boolean":
        return f"({text}::boolean)"
    return f"uc_immutable_timestamptz({text})"


def require_resource_name(resource: str) -> str:
    if RESOURCE_NAME.fullmatch(resource) is None:
        raise ValueError(f"Invalid resource type: {resource}")
    return resource


def search_document_expression(paths: tuple[str, ...]) -> str:
    """Build an immutable simple-config tsvector over declared text paths."""

    if not paths:
        raise ValueError("Search needs at least one field")
    pieces = [f"coalesce({_json_text(normalize_path(path))}, '')" for path in paths]
    joined = " || ' ' || ".join(pieces)
    return f"to_tsvector('simple', {joined})"


def search_index_name(slug: str, resource: str, paths: tuple[str, ...]) -> str:
    return index_name(slug, resource, "search:" + ",".join(paths))
