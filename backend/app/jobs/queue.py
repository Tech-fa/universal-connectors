from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.db import get_session_factory
from app.jobs.models import STATUS_QUEUED, Job
from app.logging import note_enqueued_job


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def add_job(
    session: Session,
    job_type: str,
    payload: dict[str, Any] | None = None,
    *,
    run_at: datetime | None = None,
) -> Job:
    """Queue a job in the transaction of the caller, so both are saved or neither is."""

    now = utcnow()
    job = Job(
        id=uuid.uuid4(),
        type=job_type,
        payload=dict(payload or {}),
        status=STATUS_QUEUED,
        run_at=run_at or now,
        attempts=0,
        last_error=None,
        created_at=now,
        updated_at=now,
    )
    session.add(job)
    return job


def enqueue(
    job_type: str,
    payload: dict[str, Any] | None = None,
    *,
    run_at: datetime | None = None,
) -> Job:
    session = get_session_factory()()
    try:
        job = add_job(session, job_type, payload, run_at=run_at)
        session.commit()
        session.refresh(job)
        session.expunge(job)
        note_enqueued_job(str(job.id))
        return job
    finally:
        session.close()


def schedule(
    job_type: str,
    run_at: datetime,
    payload: dict[str, Any] | None = None,
) -> Job:
    return enqueue(job_type, payload, run_at=run_at)
