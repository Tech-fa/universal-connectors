"""Second fake connector used to prove one registry line is enough."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.kit import ConnectorJob, ResourceType, ui_field

router = APIRouter()


class ExtraForm(BaseModel):
    title: str = ui_field(
        label="Title",
        help="A short title.",
        field_type="text",
        required=True,
    )


def extra_job(payload: dict[str, Any]) -> dict[str, Any]:
    return payload


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True}


slug = "extra"
name = "Extra"
description = "Second fake connector."
icon = "extra"
form = ExtraForm
resource_types = [
    ResourceType(
        name="row",
        schema={
            "type": "object",
            "required": ["id", "title"],
            "properties": {"id": {"type": "string"}, "title": {"type": "string"}},
        },
        filterable_fields=(),
    )
]
jobs = [
    ConnectorJob(
        type="extra.sync",
        handler=extra_job,
        kind="incremental",
        resource="row",
        trigger="sync",
    )
]
connection_test = test_connection
