"""Delete an integration: block it at once, then clean up in a job."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from sqlalchemy import delete, select

from app.connectors.registry import get_enabled
from app.db import get_session_factory
from app.errors import ApiError
from app.idempotency import IdempotencyKey
from app.integrations.models import Integration
from app.integrations.status import set_status
from app.integrations.store import get_integration
from app.jobs.handlers import register_handler
from app.jobs.models import (
    ACTIVE_RUN_STATUSES,
    RUN_FAILED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    Job,
    SyncRun,
)
from app.jobs.queue import enqueue, utcnow
from app.kit.context import set_vault_integration
from app.logging import set_integration_id
from app.store.models import Record

logger = logging.getLogger(__name__)

DELETE_JOB = "integration.delete"
PROVIDER_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 0.05


def request_delete(integration_id: uuid.UUID) -> dict[str, str]:
    """Mark the integration deleting, stop queued jobs, and queue the rest."""

    integration = get_integration(integration_id)
    set_integration_id(str(integration.id))
    if integration.status != "deleting":
        set_status(
            integration.id,
            "deleting",
            reason="Delete requested.",
            fix_hint="Wait until the delete finishes.",
        )
    stop_integration_jobs(integration.id)
    if not _delete_job_waiting(integration.id):
        enqueue(DELETE_JOB, {"integration_id": str(integration.id)})
    return {"status": "deleting"}


def refuse_if_deleting(integration: Integration) -> None:
    if integration.status == "deleting":
        raise ApiError("integration_deleting")


def stop_integration_jobs(integration_id: uuid.UUID) -> None:
    """Stop queued and running jobs that belong to this integration."""

    now = utcnow()
    wanted = str(integration_id)
    with get_session_factory().begin() as session:
        runs = session.scalars(
            select(SyncRun).where(
                SyncRun.integration_id == integration_id,
                SyncRun.status.in_(ACTIVE_RUN_STATUSES),
            )
        ).all()
        job_ids = {run.job_id for run in runs if run.job_id is not None}
        for run in runs:
            run.status = RUN_FAILED
            run.ended_at = now
            run.error = "The integration is being deleted."
        jobs = session.scalars(select(Job).where(Job.status.in_((STATUS_QUEUED, STATUS_RUNNING)))).all()
        for job in jobs:
            if job.type == DELETE_JOB:
                continue
            payload = job.payload or {}
            if job.id in job_ids or str(payload.get("integration_id") or "") == wanted:
                job.status = STATUS_FAILED
                job.last_error = "The integration is being deleted."
                job.updated_at = now


def run_delete_job(payload: dict[str, Any]) -> dict[str, Any]:
    raw_id = payload.get("integration_id")
    try:
        integration_id = uuid.UUID(str(raw_id))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("delete job payload is missing integration_id") from exc

    set_integration_id(str(integration_id))
    try:
        integration = get_integration(integration_id)
    except ApiError:
        return {"ok": True, "already_deleted": True}

    failed: list[str] = []
    stop_integration_jobs(integration.id)
    if not _run_provider_step("on_delete", lambda: _call_on_delete(integration)):
        failed.append("on_delete")
    if not _run_provider_step("revoke", lambda: _revoke(integration.id)):
        failed.append("revoke")
    _delete_local(integration.id)
    result: dict[str, Any] = {"ok": not failed, "failed_steps": failed}
    if failed:
        logger.warning(
            "Integration %s was deleted locally; provider cleanup failed at step %s",
            integration_id,
            ", ".join(failed),
        )
    return result


def _call_on_delete(integration: Integration) -> None:
    connector = get_enabled(integration.connector_slug)
    hook = None if connector is None else connector.on_delete
    if hook is None:
        return
    set_vault_integration(integration.id)
    try:
        hook()
    finally:
        set_vault_integration(None)


def _revoke(integration_id: uuid.UUID) -> None:
    from app.oauth import revoke_tokens

    revoke_tokens(integration_id)


def _run_provider_step(step: str, action: Any) -> bool:
    last_error: Exception | None = None
    for attempt in range(PROVIDER_ATTEMPTS):
        try:
            action()
            return True
        except Exception as exc:  # noqa: BLE001 - provider cleanup is retried, then reported
            last_error = exc
            if attempt < PROVIDER_ATTEMPTS - 1:
                time.sleep(RETRY_BACKOFF_SECONDS * (2**attempt))
    logger.warning(
        "Delete failed at step %s after %s tries: %s",
        step,
        PROVIDER_ATTEMPTS,
        type(last_error).__name__ if last_error is not None else "error",
    )
    return False


def _delete_local(integration_id: uuid.UUID) -> None:
    wanted = str(integration_id)
    with get_session_factory().begin() as session:
        session.execute(delete(Record).where(Record.integration_id == integration_id))
        jobs = session.scalars(select(Job)).all()
        for job in jobs:
            payload = job.payload or {}
            if str(payload.get("integration_id") or "") == wanted:
                session.delete(job)
        keys = session.scalars(select(IdempotencyKey)).all()
        for key in keys:
            if wanted in (key.path or ""):
                session.delete(key)
        integration = session.get(Integration, integration_id)
        if integration is not None:
            session.delete(integration)


def _delete_job_waiting(integration_id: uuid.UUID) -> bool:
    wanted = str(integration_id)
    with get_session_factory()() as session:
        jobs = session.scalars(
            select(Job).where(
                Job.type == DELETE_JOB,
                Job.status.in_((STATUS_QUEUED, STATUS_RUNNING)),
            )
        ).all()
        return any(str((job.payload or {}).get("integration_id") or "") == wanted for job in jobs)


register_handler(DELETE_JOB, run_delete_job)
