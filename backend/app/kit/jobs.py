"""Job helpers for connectors: queue work and save sync progress."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.jobs.models import Job
from app.jobs.queue import enqueue as enqueue_job
from app.jobs.queue import schedule as schedule_job


def enqueue(
    job_type: str,
    payload: dict[str, Any] | None = None,
    *,
    run_at: datetime | None = None,
) -> Job:
    return enqueue_job(job_type, payload, run_at=run_at)


def schedule(
    job_type: str,
    run_at: datetime,
    payload: dict[str, Any] | None = None,
) -> Job:
    return schedule_job(job_type, run_at, payload)


def job_context() -> Any:
    """Return the connector job that is running now."""

    from app.jobs.connector_jobs import current_job

    return current_job()


def read_position(integration_id: Any, resource: str) -> Any:
    """Return the saved sync position for an integration and resource."""

    from app.jobs.connector_jobs import get_position as load_position

    return load_position(integration_id, resource)


def request_sync(integration_id: Any, resource: str, *, mode: str = "incremental") -> Any:
    """Queue a sync. Returns None when that job is already queued or running."""

    from uuid import UUID

    from app.jobs.connector_jobs import start_sync
    from app.kit.errors import ApiError

    wanted = integration_id if isinstance(integration_id, UUID) else UUID(str(integration_id))
    try:
        return start_sync(wanted, resource, mode)
    except ApiError as exc:
        if exc.code == "conflict":
            return None
        raise



def get_position(resource: str | None = None) -> Any:
    """Return the saved sync position for this job's integration and resource."""

    from app.jobs.connector_jobs import current_job
    from app.jobs.connector_jobs import get_position as read_position

    context = current_job()
    name = resource or context.resource
    if not name:
        raise RuntimeError("A sync position needs a resource name")
    return read_position(context.integration_id, name)


def save_position(position: Any, resource: str | None = None) -> None:
    """Save the sync position after the records for this page are written."""

    from app.jobs.connector_jobs import current_job
    from app.jobs.connector_jobs import save_position as write_position

    context = current_job()
    name = resource or context.resource
    if not name:
        raise RuntimeError("A sync position needs a resource name")
    write_position(context.integration_id, name, position)


def begin_full_load() -> None:
    """Say that this job reads everything again from here on, so webhooks get no event per record.

    A backfill and a full resync are marked already. An incremental job calls this when it falls back
    to a full load.
    """

    from app.store.tracking import current_tracker

    tracker = current_tracker()
    if tracker is not None:
        tracker.full_load = True


def commit_progress(
    position: Any,
    *,
    resource: str | None = None,
    upserts: list[dict[str, Any]] | None = None,
    deletes: list[str] | None = None,
) -> None:
    """Write records and the sync position in one transaction."""

    from app.jobs.connector_jobs import commit_progress as commit_run_progress
    from app.jobs.connector_jobs import current_job

    context = current_job()
    name = resource or context.resource
    if not name:
        raise RuntimeError("A sync position needs a resource name")
    commit_run_progress(
        context.integration_id,
        name,
        position,
        upserts=upserts,
        deletes=deletes,
    )
