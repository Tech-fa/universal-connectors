"""Demo connector used only by tests."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from app.kit import (
    ConnectorIntegration,
    ConnectorJob,
    FilterableField,
    ProviderClient,
    ResourceType,
    get_connector_integration,
    get_connector_settings,
    get_provider_client,
    require_idempotency,
    ui_field,
    vault,
)
from app.kit import jobs as kit_jobs

logger = logging.getLogger("demo")

router = APIRouter()
ping_calls: list[dict[str, Any]] = []
send_calls: list[dict[str, Any]] = []
send_sleep = 0.0
send_fail = False
send_hold: threading.Event | None = None
send_entered: threading.Event | None = None


@router.get("/ping")
def ping(
    integration: ConnectorIntegration = Depends(get_connector_integration),
    settings: dict[str, Any] = Depends(get_connector_settings),
    client: ProviderClient = Depends(get_provider_client),
) -> dict[str, str]:
    ping_calls.append(
        {
            "integration_id": str(integration.id),
            "settings": dict(settings),
            "client": client,
        }
    )
    return {"status": "ok"}


class SendBody(BaseModel):
    to: str
    text: str = ""


@router.post("/send", dependencies=[Depends(require_idempotency)])
def send(body: SendBody) -> dict[str, Any]:
    if send_entered is not None:
        send_entered.set()
    if send_hold is not None:
        send_hold.wait(timeout=5)
    if send_sleep:
        time.sleep(send_sleep)
    if send_fail:
        raise RuntimeError("demo send failed")
    send_calls.append(body.model_dump())
    return {"sent": True, "count": len(send_calls), "to": body.to}


@router.get("/vault")
def vault_round_trip() -> dict[str, str]:
    vault.set("oauth_access_token", "handler-token")
    return {"token": vault.get("oauth_access_token")}


@router.get("/vault-async")
async def vault_round_trip_async() -> dict[str, str]:
    vault.set("oauth_access_token", "async-handler-token")
    return {"token": vault.get("oauth_access_token")}


@router.get("/start-job")
def start_job() -> dict[str, str]:
    logger.info("connector request starting a job")
    job = kit_jobs.enqueue("test", {"source": "uc45"})
    logger.info("connector request queued the job")
    return {"job_id": str(job.id)}


@router.get("/leak")
def leak(
    request: Request,
    settings: dict[str, Any] = Depends(get_connector_settings),
) -> None:
    secret = settings["api_token"]
    logger.error("connector used secret %s headers %s", secret, dict(request.headers))
    raise HTTPException(
        400,
        f"provider rejected {secret} auth {request.headers.get('authorization', '')}",
    )


class DemoForm(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "x-ui": {
                "steps": [
                    {"id": "account", "title": "Account"},
                    {"id": "options", "title": "Options"},
                ]
            }
        }
    )

    account_name: str = ui_field(
        label="Account name",
        help="Shown in the catalogue. See [docs](https://example.com/demo).",
        field_type="text",
        required=True,
        step="account",
        pattern=r"^[A-Za-z0-9_-]+$",
        min_length=1,
        max_length=64,
    )
    api_token: str = ui_field(
        label="API token",
        help="Stored as a secret. See [token help](https://example.com/demo/token).",
        field_type="secret",
        required=True,
        secret=True,
        step="account",
    )
    notes: str = ui_field(
        label="Notes",
        help="Optional notes in **markdown**.",
        field_type="textarea",
        required=False,
        default="",
        step="options",
    )
    page_size: int = ui_field(
        label="Page size",
        help="How many records to fetch per page.",
        field_type="number",
        required=False,
        default=25,
        minimum=1,
        maximum=100,
        step="options",
    )
    enabled: bool = ui_field(
        label="Enabled",
        help="Turn sync on or off.",
        field_type="boolean",
        required=False,
        default=True,
        step="options",
    )
    region: str = ui_field(
        label="Region",
        help="Choose one region.",
        field_type="select",
        required=True,
        options=["us", "eu"],
        step="options",
    )
    labels: list[str] = ui_field(
        label="Labels",
        help="Choose one or more labels.",
        field_type="multi-select",
        required=False,
        default=[],
        options=["alpha", "beta"],
        step="options",
    )
    start_date: str = ui_field(
        label="Start date",
        help="First day to sync.",
        field_type="date",
        required=False,
        default=None,
        step="options",
    )
    mapping_file: str = ui_field(
        label="Mapping file",
        help="Upload a JSON mapping file.",
        field_type="json-file",
        required=False,
        default=None,
        step="options",
    )


def sync_demo(payload: dict[str, Any]) -> dict[str, Any]:
    result = dict(payload)
    result["synced"] = True
    return result


REQUIRED_FIELDS = ("account_name", "api_token", "region")


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    problems = []
    for field in REQUIRED_FIELDS:
        if config.get(field) == "fail":
            problems.append(
                {
                    "field": field,
                    "message": f"The demo provider rejected {field}.",
                    "hint": f"Set {field} to a value other than fail.",
                }
            )
    if problems:
        return {"ok": False, "problems": problems}
    return {"ok": True}


slug = "demo"
name = "Demo"
description = "Fake connector used by tests."
icon = "demo"
form = DemoForm
resource_types = [
    ResourceType(
        name="message",
        schema={
            "type": "object",
            "required": ["id", "subject"],
            "properties": {
                "id": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
                "size": {"type": "number"},
                "unread": {"type": "boolean"},
                "sent_at": {"type": "string"},
                "labels": {"type": "array", "items": {"type": "string"}},
            },
        },
        filterable_fields=(
            FilterableField(path="subject", type="string"),
            FilterableField(path="size", type="number"),
            FilterableField(path="unread", type="boolean"),
            FilterableField(path="sent_at", type="datetime"),
            FilterableField(path="labels", type="string list"),
        ),
        searchable_fields=("subject", "body"),
    ),
]
jobs = [ConnectorJob(type="demo.sync", handler=sync_demo)]
connection_test = test_connection
