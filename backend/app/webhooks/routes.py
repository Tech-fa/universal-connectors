from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.scopes import IntegrationId, require_integration
from app.connectors.registry import get_enabled
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.errors import ApiError
from app.idempotency import refuse_idempotency_key, require_idempotency
from app.integrations.delete import refuse_if_deleting
from app.integrations.store import get_integration
from app.jobs.queue import utcnow
from app.logging import remember_secret, set_integration_id
from app.outbound import MAX_URL_LENGTH, AddressError, check_url, host_of
from app.pagination import ListPage, PageOf, PageParams, paginate
from app.webhooks.deliver import delete_webhook, store_target
from app.webhooks.events import queue_delivery
from app.webhooks.models import DELIVERED, Webhook, WebhookDelivery
from app.webhooks.signing import VERIFY_TEXT, new_secret

router = APIRouter(prefix="/integrations/{integration_id}/webhooks", tags=["Webhooks"])

EventType = Literal["record.added", "record.updated", "record.deleted"]
WebhookId = Annotated[
    uuid.UUID,
    Path(
        description="The `id` of the webhook, from `GET /api/integrations/{integration_id}/webhooks`.",
        examples=["3f2b8c1d-5e6a-4b7c-8d9e-0f1a2b3c4d5e"],
    ),
]

INTEGRATION_NOT_FOUND = "No integration has this id."
WEBHOOK_NOT_FOUND = "This integration has no webhook with this id."


class WebhookIn(BaseModel):
    url: str = Field(
        min_length=1,
        max_length=MAX_URL_LENGTH,
        description="The https address that receives the events. It is stored encrypted, and only its host is returned.",
        examples=["https://app.example.com/hooks/records"],
    )
    resource_types: list[str] = Field(
        min_length=1,
        description="The kinds of record to report, by `name` from"
        " `GET /api/integrations/{integration_id}/resources`.",
        examples=[["message"]],
    )
    events: list[EventType] = Field(
        min_length=1,
        description="The changes to report. A record that was deleted and comes back is `record.added`.",
        examples=[["record.added", "record.updated", "record.deleted"]],
    )


class WebhookPatch(BaseModel):
    enabled: bool = Field(
        description="False stops the deliveries. True starts them again, also after the app turned the webhook off.",
        examples=[True],
    )


class WebhookOut(BaseModel):
    id: uuid.UUID = Field(description="The id of the webhook.", examples=["3f2b8c1d-5e6a-4b7c-8d9e-0f1a2b3c4d5e"])
    integration_id: uuid.UUID = Field(
        description="The integration whose records it reports.", examples=["7c9e6679-7425-40de-944b-e07fc1f90ae7"]
    )
    host: str = Field(
        description="The host of the address. The rest may be a secret, so it is not returned.",
        examples=["app.example.com"],
    )
    resource_types: list[str] = Field(description="The kinds of record it reports.", examples=[["message"]])
    events: list[EventType] = Field(description="The changes it reports.", examples=[["record.added"]])
    enabled: bool = Field(description="False when it is turned off. Then no events are kept.", examples=[True])
    disabled_reason: str | None = Field(
        description="Why the app turned it off. Null when it is on, or when a person turned it off.",
        examples=[None, "8 tries in a row failed. The last one: The receiver answered with status 500."],
    )
    waiting: int = Field(description="How many events were not accepted yet.", ge=0, examples=[0])
    retry_at: datetime | None = Field(
        description="When the next try is, after a failure. Null when the latest try worked.",
        examples=[None, "2026-01-02T03:05:05+00:00"],
    )
    created_at: datetime = Field(description="When it was created.", examples=["2026-01-02T03:04:05+00:00"])


class WebhookCreated(WebhookOut):
    secret: str = Field(
        description="The signing secret. It is shown only in this answer, so store it at the receiver now.",
        examples=["whsec_bWFkZS11cC1zaWduaW5nLXNlY3JldC0wMTIzNDU2Nzg="],
    )


class WebhookDeleted(BaseModel):
    deleted: bool = Field(description="Always true.", examples=[True])


class DeliveryOut(BaseModel):
    id: uuid.UUID = Field(
        description="The event id: `id` in the body and the `webhook-id` header.",
        examples=["9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"],
    )
    type: EventType = Field(description="What happened to the record.", examples=["record.added"])
    resource_type: str = Field(description="The kind of record.", examples=["message"])
    external_id: str = Field(description="The id of the record at the provider.", examples=["m-1"])
    time: datetime = Field(description="When the record changed here.", examples=["2026-01-02T03:04:05+00:00"])
    status: Literal["queued", "failed", "delivered"] = Field(
        description="`queued`: not tried yet. `failed`: the latest try failed, and it is tried again while the"
        " webhook is on. `delivered`: the receiver answered with a 2xx status.",
        examples=["delivered"],
    )
    attempts: int = Field(description="How often it was tried.", ge=0, examples=[1])
    last_attempt_at: datetime | None = Field(
        description="When it was last tried. Null before the first try.", examples=["2026-01-02T03:04:06+00:00"]
    )
    last_error: str | None = Field(
        description="Why the latest try failed. Null when it did not.",
        examples=[None, "The receiver answered with status 500."],
    )


def _serialize(session: Session, webhook: Webhook) -> dict[str, Any]:
    waiting = session.scalar(
        select(func.count())
        .select_from(WebhookDelivery)
        .where(WebhookDelivery.webhook_id == webhook.id, WebhookDelivery.status != DELIVERED)
    )
    return {
        "id": str(webhook.id),
        "integration_id": str(webhook.integration_id),
        "host": webhook.host,
        "resource_types": webhook.resource_types,
        "events": webhook.events,
        "enabled": webhook.enabled,
        "disabled_reason": webhook.disabled_reason,
        "waiting": waiting or 0,
        "retry_at": webhook.retry_at,
        "created_at": webhook.created_at,
    }


def _serialize_delivery(delivery: WebhookDelivery) -> dict[str, Any]:
    return {
        "id": str(delivery.id),
        "type": delivery.event_type,
        "resource_type": delivery.resource_type,
        "external_id": delivery.external_id,
        "time": delivery.occurred_at,
        "status": delivery.status,
        "attempts": delivery.attempts,
        "last_attempt_at": delivery.last_attempt_at,
        "last_error": delivery.last_error,
    }


def _load(session: Session, integration_id: uuid.UUID, webhook_id: uuid.UUID) -> Webhook:
    webhook = session.get(Webhook, webhook_id)
    if webhook is None or webhook.integration_id != integration_id:
        raise ApiError(
            "not_found",
            "Webhook not found.",
            hint="Get the ids from GET /api/integrations/{integration_id}/webhooks.",
        )
    return webhook


@router.get(
    "",
    dependencies=[Depends(require_integration("read"))],
    **endpoint_docs(
        summary="List webhooks",
        what="Returns the webhooks of this integration, newest first, with whether each one is on and how many events"
        " wait.",
        when="Use it to see who is told about new records, or why nothing arrives.",
        side_effects="None. It only reads.",
        errors={"integration_not_found": INTEGRATION_NOT_FOUND},
        response=PageOf[WebhookOut],
    ),
)
def list_webhooks(integration_id: IntegrationId, page: PageParams) -> ListPage:
    get_integration(integration_id)
    with get_session_factory()() as session:
        return paginate(
            session,
            select(Webhook).where(Webhook.integration_id == integration_id),
            page,
            sort=Webhook.created_at,
            row_id=Webhook.id,
            serialize=lambda webhook: _serialize(session, webhook),
        )


@router.post(
    "",
    dependencies=[Depends(require_integration("manage")), Depends(refuse_idempotency_key)],
    **endpoint_docs(
        summary="Create a webhook",
        what="Sends a signed `POST` to your address when a stored record of this integration is added, updated or"
        " deleted. The body has identifiers only: `id`, `type`, `integration_id`, `resource_type`, `external_id`"
        " and `time`. Read the record itself with your API key.\n\n" + VERIFY_TEXT,
        when="Use it instead of polling with `changed_since`. The first load and a full resync send no events, so"
        " read the records once with `GET /api/integrations/{integration_id}/records/{resource}` after those.",
        side_effects="Stores the address and a new signing secret, encrypted. Changes from now on are reported."
        " Nothing is sent now.",
        errors={
            "integration_not_found": INTEGRATION_NOT_FOUND,
            "integration_deleting": "The integration is being deleted.",
            "connector_not_found": "The connector of this integration is not enabled any more.",
            "invalid_request": "The connector has no such resource type, or the address is not a valid https URL,"
            " its host was not found, or it leads to a private network.",
        },
        response=WebhookCreated,
        status_code=201,
        response_description="The webhook, with its signing secret.",
    ),
)
def create_webhook(integration_id: IntegrationId, body: WebhookIn) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    integration = get_integration(integration_id)
    refuse_if_deleting(integration)
    connector = get_enabled(integration.connector_slug)
    if connector is None:
        raise ApiError("connector_not_found")
    known = sorted(resource.name for resource in connector.resource_types)
    unknown = sorted(set(body.resource_types) - set(known))
    if unknown:
        raise ApiError(
            "invalid_request",
            f"Unknown resource type {unknown[0]}.",
            hint="Send names from details.resource_types.",
            details={"resource_types": known},
        )
    url = body.url.strip()
    try:
        target = check_url(url)
    except AddressError as exc:
        raise ApiError("invalid_request", str(exc), hint=exc.hint) from None
    secret = new_secret()
    remember_secret(secret)
    with get_session_factory().begin() as session:
        webhook = Webhook(
            id=uuid.uuid4(),
            integration_id=integration_id,
            host=host_of(target.url),
            resource_types=sorted(set(body.resource_types)),
            events=sorted(set(body.events)),
            enabled=True,
            failures=0,
            created_at=utcnow(),
        )
        session.add(webhook)
        store_target(session, webhook, url, secret)
        return {**_serialize(session, webhook), "secret": secret}


@router.patch(
    "/{webhook_id}",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Turn a webhook on or off",
        what="Stops or starts the deliveries. To change the address, the resource types or the events, create a new"
        " webhook and delete this one.",
        when="Use it to start a webhook again that the app turned off, after the receiver was repaired.",
        side_effects="While it is off, changes are not kept for it: read them with `changed_since`. Events that waited"
        " already are kept for 7 days. Turning it on sends those now, and starts the count of failures again.",
        errors={"integration_not_found": INTEGRATION_NOT_FOUND, "not_found": WEBHOOK_NOT_FOUND},
        response=WebhookOut,
    ),
)
def change_webhook(integration_id: IntegrationId, webhook_id: WebhookId, body: WebhookPatch) -> dict[str, Any]:
    get_integration(integration_id)
    with get_session_factory().begin() as session:
        webhook = _load(session, integration_id, webhook_id)
        webhook.enabled = body.enabled
        webhook.disabled_reason = None
        webhook.retry_at = None
        webhook.failures = 0
        if body.enabled:
            queue_delivery(session, webhook, utcnow())
        return _serialize(session, webhook)


@router.delete(
    "/{webhook_id}",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Delete a webhook",
        what="Deletes the webhook with its address, its signing secret and its list of deliveries.",
        when="Use it when the receiver should not be told any more.",
        side_effects="Events that wait are dropped. This cannot be undone.",
        errors={"integration_not_found": INTEGRATION_NOT_FOUND, "not_found": WEBHOOK_NOT_FOUND},
        response=WebhookDeleted,
    ),
)
def remove_webhook(integration_id: IntegrationId, webhook_id: WebhookId) -> dict[str, bool]:
    get_integration(integration_id)
    with get_session_factory().begin() as session:
        delete_webhook(session, _load(session, integration_id, webhook_id))
    return {"deleted": True}


@router.get(
    "/{webhook_id}/deliveries",
    dependencies=[Depends(require_integration("read"))],
    **endpoint_docs(
        summary="List deliveries of a webhook",
        what="Returns the events of one webhook, newest first, with how the latest try of each one went. Delivered"
        " events are kept for 7 days.",
        when="Use it to find out why an event did not arrive.",
        side_effects="None. It only reads.",
        errors={"integration_not_found": INTEGRATION_NOT_FOUND, "not_found": WEBHOOK_NOT_FOUND},
        response=PageOf[DeliveryOut],
    ),
)
def list_deliveries(integration_id: IntegrationId, webhook_id: WebhookId, page: PageParams) -> ListPage:
    get_integration(integration_id)
    with get_session_factory()() as session:
        _load(session, integration_id, webhook_id)
        return paginate(
            session,
            select(WebhookDelivery).where(WebhookDelivery.webhook_id == webhook_id),
            page,
            sort=WebhookDelivery.occurred_at,
            row_id=WebhookDelivery.id,
            serialize=_serialize_delivery,
        )
