"""Validate stored provider data against the declared JSON Schema."""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError


def check_schema(schema: dict[str, Any]) -> None:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"JSON Schema is invalid: {exc.message}") from exc


def validate_data(schema: dict[str, Any], data: dict[str, Any]) -> None:
    validator = Draft202012Validator(schema)
    try:
        validator.validate(data)
    except ValidationError as exc:
        raise ValueError(f"Record data does not match the resource schema: {exc.message}") from exc
