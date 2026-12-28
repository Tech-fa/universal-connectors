from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from app.db import get_session_factory
from app.jobs.models import STATUS_QUEUED, Job
from app.logging import note_enqueued_job


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def enqueue(
    job_type: str,
    payload: dict[str, Any] | None = None,
    *,
    run_at: datetime | None = None,
) -> Job:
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
    session = get_session_factory()()
    try:
        session.add(job)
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
