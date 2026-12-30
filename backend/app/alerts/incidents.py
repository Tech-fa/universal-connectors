"""Follow integrations that stop working, and queue one alert and one recovery message for each time.

``note_status`` runs inside the transaction that changes the status, so a restart cannot lose an
alert. Each delivery is one job. It carries the number of the attempt, so a job that runs again after
a restart does not send what is saved as sent. A message is repeated only when nobody can know whether
it arrived: the receiver did not answer in time, or the app stopped before the answer was saved.
Losing it would be worse.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.alerts.messages import broken_message, message_body, recovered_message
from app.alerts.models import ALERTED, ROW_ID, SENDING, WAITING, AlertIncident, AlertSettings
from app.connectors.registry import get_enabled
from app.db import get_session_factory
from app.integrations.models import Integration
from app.jobs.handlers import register_handler
from app.jobs.queue import add_job, utcnow
from app.jobs.worker import wait_out_outage
from app.logging import note_enqueued_job, redact_text
from app.outbound import AddressError, DeliveryError, post_json
from app.vault import VaultError, read_install_secret

logger = logging.getLogger(__name__)

DELIVER_JOB = "alerts.deliver"
URL_SECRET = "alerts.webhook_url"

GRACE = timedelta(minutes=5)
# About two hours in all. Then the delivery is given up, and the Alerts page shows why.
RETRY_DELAYS = tuple(timedelta(minutes=minutes) for minutes in (1, 2, 4, 8, 16, 32, 60))

ALERT = "alert"
RECOVERY = "recovery"
BROKEN_STATUSES = frozenset({"error", "disconnected"})


def note_status(
    session: Session, integration_id: uuid.UUID, status: str, *, reason: str, fix_hint: str | None, now: datetime
) -> None:
    """Record what a status change means for alerts. The caller holds the lock on the integration."""

    if session.get(AlertSettings, ROW_ID) is None:
        return
    incident = _open_incident(session, integration_id)
    if status in BROKEN_STATUSES:
        if incident is None:
            incident = AlertIncident(
                id=uuid.uuid4(),
                integration_id=integration_id,
                state=WAITING,
                # A recovery that was not told yet is over. The receiver still thinks that it is broken.
                maybe_told=_drop_untold_recovery(session, integration_id),
                attempt=1,
                started_at=now,
            )
            session.add(incident)
            _queue(session, incident, ALERT, now + GRACE)
        _describe(incident, status, reason, fix_hint)
    elif incident is None or incident.state == SENDING:
        if incident is not None and status == "active":
            incident.recovered_at = now  # the result of the call decides whether there is an alert to take back
    elif status == "deleting" or (status != "connecting" and incident.state == WAITING and not incident.maybe_told):
        session.delete(incident)
    elif status == "active":
        incident.recovered_at = now
        _alerted(session, incident)
    # A pause keeps an incident that was told, so that the resume tells the end of it.


def note_reason(
    session: Session, integration_id: uuid.UUID, status: str, *, reason: str, fix_hint: str | None
) -> None:
    """Keep the latest reason of a failure that goes on. It never starts an incident."""

    if status in BROKEN_STATUSES:
        incident = _open_incident(session, integration_id)
        if incident is not None:
            _describe(incident, status, reason, fix_hint)


def _open_incident(session: Session, integration_id: uuid.UUID) -> AlertIncident | None:
    return session.scalar(
        select(AlertIncident)
        .where(AlertIncident.integration_id == integration_id, AlertIncident.recovered_at.is_(None))
        .with_for_update()
    )


def _drop_untold_recovery(session: Session, integration_id: uuid.UUID) -> bool:
    dropped = session.execute(
        delete(AlertIncident)
        .where(AlertIncident.integration_id == integration_id, AlertIncident.recovered_at.is_not(None))
        .returning(AlertIncident.id)
    )
    return dropped.first() is not None


def _describe(incident: AlertIncident, status: str, reason: str, fix_hint: str | None) -> None:
    incident.status = status
    incident.reason = redact_text(reason)
    incident.fix_hint = None if fix_hint is None else redact_text(fix_hint)


def deliver(payload: dict[str, Any]) -> dict[str, Any]:
    """Job handler: send one message. A failure queues the next attempt and fails this job."""

    incident_id = uuid.UUID(str(payload["incident_id"]))
    kind, attempt = str(payload["kind"]), int(payload["attempt"])
    try:
        call = _begin(incident_id, kind, attempt)
        if call is None:
            return {**payload, "sent": False}
        post_json(*call)
    except Exception as exc:
        error = str(exc)
        if not isinstance(exc, (AddressError, DeliveryError, VaultError)):
            # Only the type: the text of a database error can hold values.
            logger.error("Could not send an alert: %s", type(exc).__name__)
            error = "The message could not be sent. The log has the error."
        maybe_told = isinstance(exc, DeliveryError) and exc.maybe_delivered
        wait_out_outage(lambda: _failed(incident_id, kind, attempt, error, maybe_told), "a failed alert")
        raise
    wait_out_outage(lambda: _sent(incident_id, kind, attempt), "a sent alert")
    return {**payload, "sent": True}


def save_result(session: Session, error: str | None) -> None:
    """Keep the last result for the Alerts page. Does nothing when alerts were turned off meanwhile."""

    settings = session.get(AlertSettings, ROW_ID, with_for_update=True)
    if settings is None:
        return
    settings.last_error = error
    if error is None:
        settings.last_error_at = None
        settings.last_sent_at = utcnow()
    else:
        settings.last_error_at = utcnow()


def _begin(incident_id: uuid.UUID, kind: str, attempt: int) -> tuple[str, dict[str, Any]] | None:
    """Return the address and the body to send, or None when there is nothing to send any more."""

    with get_session_factory().begin() as session:
        incident = _locked(session, incident_id, kind, attempt)
        if incident is None:
            return None
        if session.get(AlertSettings, ROW_ID) is None:
            session.delete(incident)
            return None
        if incident.state == SENDING:
            incident.maybe_told = True  # a restart cut off this call, and it may have arrived
        integration = session.get_one(Integration, incident.integration_id)
        if kind == ALERT and (incident.recovered_at is not None or integration.status == "paused"):
            _settle(session, incident)
            return None
        if kind == RECOVERY and integration.status != "active":
            session.delete(incident)
            return None
        connector = get_enabled(integration.connector_slug)
        connector_name = integration.connector_slug if connector is None else connector.name
        if kind == ALERT:
            incident.state = SENDING
            text = broken_message(integration, connector_name, incident)
        else:
            text = recovered_message(integration, connector_name)
        url = str(read_install_secret(session, URL_SECRET))
        return url, message_body(url, text)


def _sent(incident_id: uuid.UUID, kind: str, attempt: int) -> None:
    with get_session_factory().begin() as session:
        incident = _locked(session, incident_id, kind, attempt)
        if incident is not None and kind == ALERT:
            _alerted(session, incident)
        elif incident is not None:
            session.delete(incident)
        save_result(session, None)


def _failed(incident_id: uuid.UUID, kind: str, attempt: int, error: str, maybe_told: bool) -> None:
    with get_session_factory().begin() as session:
        incident = _locked(session, incident_id, kind, attempt)
        save_result(session, error)
        if incident is None:
            return
        given_up = attempt > len(RETRY_DELAYS)
        if kind == ALERT:
            incident.state = WAITING
            incident.maybe_told = incident.maybe_told or maybe_told
            if given_up or incident.recovered_at is not None:
                _settle(session, incident)
                return
        elif given_up:
            session.delete(incident)
            return
        incident.attempt = attempt + 1
        _queue(session, incident, kind, utcnow() + RETRY_DELAYS[attempt - 1])


def _settle(session: Session, incident: AlertIncident) -> None:
    """End an alert that is not tried again. If it may have arrived, its end is still told."""

    if incident.maybe_told:
        _alerted(session, incident)
    else:
        session.delete(incident)


def _alerted(session: Session, incident: AlertIncident) -> None:
    incident.state = ALERTED
    incident.attempt = 1
    if incident.recovered_at is not None:
        _queue(session, incident, RECOVERY, utcnow())


def _locked(session: Session, incident_id: uuid.UUID, kind: str, attempt: int) -> AlertIncident | None:
    """Lock the incident, if this delivery is the one it waits for."""

    incident = session.get(AlertIncident, incident_id, with_for_update=True)
    if incident is None or incident.attempt != attempt or (kind == ALERT) == (incident.state == ALERTED):
        return None
    return incident


def _queue(session: Session, incident: AlertIncident, kind: str, run_at: datetime) -> None:
    payload = {"incident_id": str(incident.id), "kind": kind, "attempt": incident.attempt}
    note_enqueued_job(str(add_job(session, DELIVER_JOB, payload, run_at=run_at).id))


register_handler(DELIVER_JOB, deliver)
