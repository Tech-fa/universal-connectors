"""Delete old finished sync runs, worker jobs and webhook deliveries once a day."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select

from app.db import get_session_factory
from app.jobs.handlers import register_handler
from app.jobs.models import (
    RUN_FAILED,
    RUN_SUCCEEDED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    Job,
    SyncRun,
)
from app.jobs.queue import schedule, utcnow

RETENTION_JOB = "jobs.retention"
RETENTION_INTERVAL = timedelta(days=1)
KEEP_FINISHED = timedelta(days=7)
FINISHED_RUN_STATUSES = (RUN_SUCCEEDED, RUN_FAILED)
FINISHED_JOB_STATUSES = (STATUS_SUCCEEDED, STATUS_FAILED)


def _job_exists(*statuses: str) -> bool:
    with get_session_factory()() as session:
        found = session.scalar(
            select(Job.id).where(Job.type == RETENTION_JOB, Job.status.in_(statuses)).limit(1)
        )
    return found is not None


def start_retention() -> None:
    """Queue the first run, unless one is waiting or was interrupted and will be resumed."""

    if not _job_exists(STATUS_QUEUED, STATUS_RUNNING):
        schedule(RETENTION_JOB, utcnow())


def run_retention_job(_payload: dict[str, Any]) -> dict[str, Any]:
    now = utcnow()
    # The next run comes first, so a failed delete does not end the daily runs. A resumed job
    # may already have queued it.
    if not _job_exists(STATUS_QUEUED):
        schedule(RETENTION_JOB, now + RETENTION_INTERVAL)
    cutoff = now - KEEP_FINISHED
    # Scheduling reads the finished run that ended last, and recovery the one created last.
    # Without them a connect job would run again, and an older failure would be retried.
    latest = (
        select(
            SyncRun.integration_id,
            SyncRun.job_type,
            func.max(SyncRun.ended_at).label("ended_at"),
            func.max(SyncRun.created_at).label("created_at"),
        )
        .where(SyncRun.status.in_(FINISHED_RUN_STATUSES))
        .group_by(SyncRun.integration_id, SyncRun.job_type)
        .subquery()
    )
    from app.webhooks.deliver import delete_old_deliveries

    with get_session_factory().begin() as session:
        delete_old_deliveries(session, cutoff)
        runs = session.scalars(
            delete(SyncRun)
            .where(
                SyncRun.integration_id == latest.c.integration_id,
                SyncRun.job_type == latest.c.job_type,
                SyncRun.status.in_(FINISHED_RUN_STATUSES),
                SyncRun.ended_at < cutoff,
                SyncRun.ended_at < latest.c.ended_at,
                SyncRun.created_at < latest.c.created_at,
            )
            .returning(SyncRun.id)
            .execution_options(synchronize_session=False)
        ).all()
        jobs = session.scalars(
            delete(Job)
            .where(Job.status.in_(FINISHED_JOB_STATUSES), Job.updated_at < cutoff)
            .returning(Job.id)
            .execution_options(synchronize_session=False)
        ).all()
    return {"deleted_runs": len(runs), "deleted_jobs": len(jobs)}


register_handler(RETENTION_JOB, run_retention_job)
