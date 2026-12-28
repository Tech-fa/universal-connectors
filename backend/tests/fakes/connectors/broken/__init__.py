"""Broken connector declaration: slug is missing."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.kit import ConnectorJob, ResourceType, ui_field

router = APIRouter()


class BrokenForm(BaseModel):
    token: str = ui_field(
        label="Token",
        help="Unused because this declaration is broken.",
        field_type="secret",
        secret=True,
    )


def noop_job(payload: dict[str, Any]) -> dict[str, Any]:
    return payload


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    return {"ok": False}


name = "Broken"
description = "Missing slug on purpose."
icon = "broken"
form = BrokenForm
resource_types = [
    ResourceType(
        name="item",
        schema={"type": "object", "properties": {"id": {"type": "string"}}},
    )
]
jobs = [ConnectorJob(type="broken.noop", handler=noop_job, trigger="sync")]
connection_test = test_connection
