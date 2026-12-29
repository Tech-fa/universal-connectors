"""Demo connector used only by tests."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.kit import (
    ConnectorIntegration,
    ConnectorJob,
    FilterableField,
    ProviderClient,
    ResourceType,
    Workflow,
    WorkflowStep,
    endpoint_docs,
    get_connector_integration,
    get_connector_settings,
    get_provider_client,
    require_idempotency,
    ui_field,
    vault,
)
from app.kit import jobs as kit_jobs
from app.kit import store as kit_store
from app.kit.errors import ApiError, RateLimitError, RetryableError

logger = logging.getLogger("demo")

router = APIRouter()
ping_calls: list[dict[str, Any]] = []
send_calls: list[dict[str, Any]] = []
send_sleep = 0.0
send_fail = False
send_code: str | None = None
send_hold: threading.Event | None = None
send_entered: threading.Event | None = None
provider_messages: list[dict[str, Any]] = []
fail_times = 0
rate_limit_until: datetime | None = None
crash_before_position = False
sync_calls = 0


def reset_sync_fakes() -> None:
    global fail_times, rate_limit_until, crash_before_position, sync_calls
    provider_messages[:] = [
        {
            "id": "m-1",
            "subject": "Hello",
            "body": "World",
            "size": 12,
            "unread": True,
            "sent_at": "2026-01-02T03:04:05Z",
            "labels": ["inbox"],
        },
        {
            "id": "m-2",
            "subject": "Second",
            "body": "Mail",
            "size": 8,
            "unread": False,
            "sent_at": "2026-01-02T04:05:06Z",
            "labels": ["inbox"],
        },
    ]
    fail_times = 0
    rate_limit_until = None
    crash_before_position = False
    sync_calls = 0


reset_sync_fakes()


class PingOut(BaseModel):
    status: str = Field(description="Always `ok`.", examples=["ok"])


class SendOut(BaseModel):
    sent: bool = Field(description="Always true.", examples=[True])
    count: int = Field(description="How many messages were sent since the start.", examples=[1])
    to: str = Field(description="The recipient.", examples=["jane@example.com"])


class TokenOut(BaseModel):
    token: str = Field(description="The token that was stored and read back.", examples=["made-up-token"])


class JobOut(BaseModel):
    job_id: str = Field(description="The id of the queued job.", examples=["5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b"])


VAULT_DOCS = endpoint_docs(
    summary="Store and read a token",
    what="Writes a made-up access token to the vault of the integration and returns it.",
    when="Use it in tests of the vault.",
    side_effects="Replaces the stored access token of the integration.",
    response=TokenOut,
)


@router.get(
    "/ping",
    **endpoint_docs(
        summary="Ping the demo provider",
        what="Answers `ok` when the integration can be used.",
        when="Use it to check that a key reaches the integration.",
        side_effects="None.",
        response=PingOut,
    ),
)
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
    to: str = Field(description="The email address to send to.", examples=["jane@example.com"])
    text: str = Field("", description="The text of the message.", examples=["Hello Jane"])


@router.post(
    "/send",
    dependencies=[Depends(require_idempotency)],
    **endpoint_docs(
        summary="Send a message",
        what="Sends one message through the demo provider.",
        when="Use it to try a call that must not run twice. Send an `Idempotency-Key`.",
        side_effects="A real provider would send the message to the recipient. The demo only counts it.",
        response=SendOut,
    ),
)
def send(body: SendBody) -> dict[str, Any]:
    if send_entered is not None:
        send_entered.set()
    if send_hold is not None:
        send_hold.wait(timeout=5)
    if send_sleep:
        time.sleep(send_sleep)
    if send_fail:
        raise RuntimeError("demo send failed")
    if send_code is not None:
        raise ApiError(send_code)
    send_calls.append(body.model_dump())
    return {"sent": True, "count": len(send_calls), "to": body.to}


@router.get("/vault", **VAULT_DOCS)
def vault_round_trip() -> dict[str, str]:
    vault.set("oauth_access_token", "handler-token")
    return {"token": vault.get("oauth_access_token")}


@router.get("/vault-async", **VAULT_DOCS)
async def vault_round_trip_async() -> dict[str, str]:
    vault.set("oauth_access_token", "async-handler-token")
    return {"token": vault.get("oauth_access_token")}


@router.get(
    "/start-job",
    **endpoint_docs(
        summary="Queue a test job",
        what="Puts one test job on the queue and returns its id.",
        when="Use it in tests of the job log.",
        side_effects="Queues a job. Every call queues one more.",
        response=JobOut,
    ),
)
def start_job() -> dict[str, str]:
    logger.info("connector request starting a job")
    job = kit_jobs.enqueue("test", {"source": "uc45"})
    logger.info("connector request queued the job")
    return {"job_id": str(job.id)}


@router.get(
    "/leak",
    **endpoint_docs(
        summary="Fail with a secret in the text",
        what="Always fails, with a secret in the error text that the core must remove.",
        when="Use it in tests of the redaction.",
        side_effects="Writes an error to the log.",
        errors={"invalid_request": "Always."},
        response=PingOut,
    ),
)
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
    """Copy provider messages into the record store and save the sync position."""

    global fail_times, sync_calls
    sync_calls += 1
    if rate_limit_until is not None:
        raise RateLimitError("provider returned 429", retry_at=rate_limit_until)
    if fail_times > 0:
        fail_times -= 1
        raise RetryableError("temporary demo failure")

    context = kit_jobs.job_context()
    mode = str(payload.get("mode") or context.mode)
    resource = str(payload.get("resource") or context.resource or "message")
    integration_id = context.integration_id
    for item in provider_messages:
        kit_store.upsert(integration_id, resource, str(item["id"]), dict(item))
    if crash_before_position:
        raise RuntimeError("crash before the position was saved")
    kit_jobs.save_position({"cursor": str(len(provider_messages)), "mode": mode})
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
                "id": {"type": "string", "description": "The id of the message.", "examples": ["m-1"]},
                "subject": {"type": "string", "description": "The subject.", "examples": ["Invoice 42"]},
                "body": {"type": "string", "description": "The text.", "examples": ["See the attached invoice."]},
                "size": {"type": "number", "description": "The size in kilobytes.", "examples": [12]},
                "unread": {"type": "boolean", "description": "True until it was read.", "examples": [True]},
                "sent_at": {
                    "type": "string",
                    "description": "When it was sent, ISO 8601.",
                    "examples": ["2026-01-02T03:04:05Z"],
                },
                "labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The labels of the message.",
                    "examples": [["inbox"]],
                },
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
jobs = [
    ConnectorJob(
        type="demo.sync",
        handler=sync_demo,
        kind="incremental",
        resource="message",
        schedule="1h",
        trigger="sync",
    ),
    ConnectorJob(
        type="demo.backfill",
        handler=sync_demo,
        kind="backfill",
        resource="message",
        trigger="sync",
    ),
    ConnectorJob(
        type="demo.renew",
        handler=sync_demo,
        kind="subscription_renewal",
        resource="message",
        schedule="1d",
        trigger="sync",
    ),
]
connection_test = test_connection
workflows = [
    Workflow(
        name="Send a message",
        description="Find an active integration, then send one message.",
        steps=(
            WorkflowStep(
                operation_id="list_integrations_api_integrations_get",
                instruction="Keep the id of an active demo integration.",
            ),
            WorkflowStep(
                operation_id="send_demo_integration__integration_id__send_post",
                instruction="Send the message. Repeat the same Idempotency-Key to retry safely.",
            ),
        ),
    ),
]
