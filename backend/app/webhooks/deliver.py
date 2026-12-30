"""Send the events that wait, oldest first, one webhook at a time.

The events are rows, and the job only says which webhook to look at. An event stays until the receiver
accepted it, so a restart does not lose it. When the app stops after the call and before the result is
saved, the event is sent again with the same id.

A failure holds back the later events of that webhook too: a receiver that is down is asked once per
wait, not once per event, and the events arrive in order.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.db import get_session_factory
from app.jobs.handlers import register_handler
from app.jobs.queue import utcnow
from app.jobs.worker import wait_out_outage
from app.outbound import AddressError, DeliveryError, json_bytes, post_bytes
from app.vault import VaultError, delete_secrets, read_secret, store_secrets
from app.webhooks.events import DELIVER_JOB, queue_delivery
from app.webhooks.models import DELIVERED, FAILED, Webhook, WebhookDelivery
from app.webhooks.signing import signed_headers

logger = logging.getLogger(__name__)

# About two hours in all. Then the webhook is turned off.
RETRY_DELAYS = tuple(timedelta(minutes=minutes) for minutes in (1, 2, 4, 8, 16, 32, 60))
MAX_TRIES = len(RETRY_DELAYS) + 1
# The job worker has one thread. After this time the other jobs get a turn.
TURN_SECONDS = 5.0


@dataclass(frozen=True)
class Call:
    delivery_id: uuid.UUID
    url: str
    body: bytes
    headers: dict[str, str]


def deliver(payload: dict[str, Any]) -> dict[str, Any]:
    """Job handler: send what waits for one webhook, until the first failure or the end of the turn."""

    webhook_id = uuid.UUID(str(payload["webhook_id"]))
    turn_ends = time.monotonic() + TURN_SECONDS
    sent = 0
    while True:
        call: Call | None = None
        try:
            call = _next(webhook_id, more_time=time.monotonic() < turn_ends)
            if call is None:
                return {**payload, "sent": sent}
            post_bytes(call.url, call.body, call.headers)
        except Exception as exc:
            error = str(exc)
            if not isinstance(exc, (AddressError, DeliveryError, VaultError)):
                # Only the type: the text of a database error can hold values.
                logger.error("Could not send a webhook: %s", type(exc).__name__)
                error = "The event could not be sent. The log has the error."
            delivery_id = None if call is None else call.delivery_id
            wait_out_outage(lambda: _failed(webhook_id, delivery_id, error), "a failed webhook delivery")
            raise
        delivered = call.delivery_id
        wait_out_outage(lambda: _delivered(webhook_id, delivered), "a webhook delivery")
        sent += 1


def store_target(session: Session, webhook: Webhook, url: str, secret: str) -> None:
    store_secrets(session, webhook.integration_id, {_url_name(webhook): url, _secret_name(webhook): secret})


def delete_webhook(session: Session, webhook: Webhook) -> None:
    delete_secrets(session, webhook.integration_id, [_url_name(webhook), _secret_name(webhook)])
    session.delete(webhook)


def delete_old_deliveries(session: Session, cutoff: datetime) -> None:
    """Delete old events that were delivered, or that wait for a webhook that is off."""

    off = select(Webhook.id).where(~Webhook.enabled)
    session.execute(
        delete(WebhookDelivery)
        .where(
            WebhookDelivery.occurred_at < cutoff,
            or_(WebhookDelivery.status == DELIVERED, WebhookDelivery.webhook_id.in_(off)),
        )
        .execution_options(synchronize_session=False)
    )


def _url_name(webhook: Webhook) -> str:
    return f"webhook:{webhook.id}:url"


def _secret_name(webhook: Webhook) -> str:
    return f"webhook:{webhook.id}:secret"


def _next(webhook_id: uuid.UUID, *, more_time: bool) -> Call | None:
    """Return the oldest event that waits, signed. None when there is nothing to send now."""

    now = utcnow()
    with get_session_factory().begin() as session:
        webhook = session.get(Webhook, webhook_id)
        if webhook is None or not webhook.enabled or (webhook.retry_at is not None and webhook.retry_at > now):
            return None
        waiting = _oldest_waiting(session, webhook_id)
        if waiting is None:
            return None
        if not more_time:
            queue_delivery(session, webhook, now)
            return None
        body = json_bytes(
            {
                "id": str(waiting.id),
                "type": waiting.event_type,
                "integration_id": str(webhook.integration_id),
                "resource_type": waiting.resource_type,
                "external_id": waiting.external_id,
                "time": waiting.occurred_at.isoformat(),
            }
        )
        url = str(read_secret(session, webhook.integration_id, _url_name(webhook)))
        secret = str(read_secret(session, webhook.integration_id, _secret_name(webhook)))
        headers = signed_headers(secret, str(waiting.id), int(now.timestamp()), body)
        return Call(waiting.id, url, body, headers)


def _oldest_waiting(session: Session, webhook_id: uuid.UUID) -> WebhookDelivery | None:
    return session.scalar(
        select(WebhookDelivery)
        .where(WebhookDelivery.webhook_id == webhook_id, WebhookDelivery.status != DELIVERED)
        .order_by(WebhookDelivery.seq)
        .limit(1)
    )


def _locked(session: Session, webhook_id: uuid.UUID) -> Webhook | None:
    # Weaker than a full lock, so it does not wait for a sync that is adding events.
    return session.get(Webhook, webhook_id, with_for_update={"key_share": True})


def _delivered(webhook_id: uuid.UUID, delivery_id: uuid.UUID) -> None:
    with get_session_factory().begin() as session:
        webhook = _locked(session, webhook_id)
        delivery = session.get(WebhookDelivery, delivery_id)
        if webhook is None or delivery is None:
            return
        webhook.failures = 0
        webhook.retry_at = None
        delivery.status = DELIVERED
        delivery.attempts += 1
        delivery.last_attempt_at = utcnow()
        delivery.last_error = None


def _failed(webhook_id: uuid.UUID, delivery_id: uuid.UUID | None, error: str) -> None:
    now = utcnow()
    with get_session_factory().begin() as session:
        webhook = _locked(session, webhook_id)
        if webhook is None:
            return
        if delivery_id is None:
            delivery = _oldest_waiting(session, webhook_id)
        else:
            delivery = session.get(WebhookDelivery, delivery_id)
        if delivery is not None:
            delivery.status = FAILED
            delivery.attempts += 1
            delivery.last_attempt_at = now
            delivery.last_error = error
        if not webhook.enabled:  # a person turned it off during the call
            return
        webhook.failures += 1
        if webhook.failures >= MAX_TRIES:
            webhook.enabled = False
            webhook.retry_at = None
            webhook.disabled_reason = f"{MAX_TRIES} tries in a row failed. The last one: {error}"
            logger.warning("Webhook %s was turned off after %s failed tries", webhook_id, MAX_TRIES)
            return
        webhook.retry_at = now + RETRY_DELAYS[webhook.failures - 1]
        queue_delivery(session, webhook, webhook.retry_at)


register_handler(DELIVER_JOB, deliver)
