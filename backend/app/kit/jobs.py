"""Job helpers for connectors. enqueue writes to the durable queue."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.jobs.models import Job
from app.jobs.queue import enqueue as enqueue_job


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
    raise NotImplementedError("kit.jobs.schedule is filled by a later ticket")
