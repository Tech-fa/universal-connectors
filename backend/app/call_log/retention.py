"""Delete old API call log rows once a day."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select

from app.call_log.models import ApiCall
from app.db import get_session_factory
from app.jobs import register_handler, schedule
from app.jobs.models import STATUS_QUEUED, STATUS_RUNNING, Job
from app.jobs.queue import utcnow
from app.settings import load_settings

RETENTION_JOB = "call_log.retention"
RETENTION_INTERVAL = timedelta(days=1)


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
    cutoff = now - timedelta(days=load_settings().CALL_LOG_RETENTION_DAYS)
    with get_session_factory()() as session:
        deleted = session.scalars(
            delete(ApiCall).where(ApiCall.time < cutoff).returning(ApiCall.id)
        ).all()
        session.commit()
    return {"deleted": len(deleted)}


register_handler(RETENTION_JOB, run_retention_job)
