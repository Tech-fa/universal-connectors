"""Turn record changes into events that wait for delivery.

``record_changes`` runs in the transaction that changes the records. So an event is never lost, and
never sent for a change that was undone.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.jobs.queue import add_job
from app.logging import note_enqueued_job
from app.store.tracking import current_tracker
from app.webhooks.models import QUEUED, Webhook, WebhookDelivery

DELIVER_JOB = "webhooks.deliver"


def record_changes(
    session: Session,
    integration_id: uuid.UUID,
    resource_type: str,
    changes: Sequence[tuple[str, str]],
    now: datetime,
) -> None:
    """Queue ``changes``, pairs of event type and external id, for each webhook that wants them."""

    tracker = current_tracker()
    if not changes or (tracker is not None and tracker.full_load):
        return
    # The lock only holds off a delete of the webhook until the events are saved.
    webhooks = session.scalars(
        select(Webhook)
        .where(Webhook.integration_id == integration_id, Webhook.enabled)
        .order_by(Webhook.created_at)
        .with_for_update(read=True, key_share=True)
    ).all()
    for webhook in webhooks:
        if resource_type not in webhook.resource_types:
            continue
        wanted = [change for change in changes if change[0] in webhook.events]
        if not wanted:
            continue
        session.add_all(
            WebhookDelivery(
                id=uuid.uuid4(),
                webhook_id=webhook.id,
                event_type=event_type,
                resource_type=resource_type,
                external_id=external_id,
                occurred_at=now,
                status=QUEUED,
                attempts=0,
            )
            for event_type, external_id in wanted
        )
        queue_delivery(session, webhook, now)


def queue_delivery(session: Session, webhook: Webhook, run_at: datetime) -> None:
    """Queue a job that sends what waits. One job too many does no harm: it finds nothing to send."""

    # A delete of the integration finds the job by integration_id, and stops it.
    payload = {"webhook_id": str(webhook.id), "integration_id": str(webhook.integration_id)}
    note_enqueued_job(str(add_job(session, DELIVER_JOB, payload, run_at=run_at).id))
