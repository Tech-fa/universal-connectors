from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from app.db import get_session_factory
from app.jobs import handlers as _handlers  # noqa: F401  # registers built-in job types
from app.jobs.handlers import get_handler
from app.jobs.models import STATUS_FAILED, STATUS_QUEUED, STATUS_RUNNING, STATUS_SUCCEEDED, Job
from app.jobs.queue import utcnow
from app.logging import bind_job, clear_context, redact_text

POLL_INTERVAL_SECONDS = 0.25
SAVE_RETRY_SECONDS = 1.0

logger = logging.getLogger(__name__)

_stop = threading.Event()
_thread: threading.Thread | None = None
_lock = threading.Lock()


class WorkerStopping(Exception):
    """The app stops during a database outage. The job stays running, so the next start resumes it."""


def worker_running() -> bool:
    thread = _thread
    return thread is not None and thread.is_alive()


def requeue_interrupted_jobs() -> None:
    now = utcnow()
    session = get_session_factory()()
    try:
        session.execute(
            update(Job)
            .where(Job.status == STATUS_RUNNING)
            .values(status=STATUS_QUEUED, updated_at=now)
        )
        session.commit()
    finally:
        session.close()


def claim_due_job() -> Job | None:
    now = utcnow()
    session = get_session_factory()()
    try:
        job = session.scalars(
            select(Job)
            .where(Job.status == STATUS_QUEUED, Job.run_at <= now)
            .order_by(Job.run_at, Job.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        ).first()
        if job is None:
            session.commit()
            return None
        job.status = STATUS_RUNNING
        job.attempts = job.attempts + 1
        job.updated_at = now
        session.commit()
        session.expunge(job)
        return job
    finally:
        session.close()


def finish_job(job_id: object, *, status: str, payload: dict[str, Any] | None, error: str | None) -> None:
    now = utcnow()
    session = get_session_factory()()
    try:
        job = session.get(Job, job_id)
        if job is None:
            session.commit()
            return
        job.status = status
        job.updated_at = now
        job.last_error = error
        if payload is not None:
            job.payload = payload
        session.commit()
    finally:
        session.close()


def save_outcome(job_id: object, *, status: str, payload: dict[str, Any] | None, error: str | None) -> None:
    """Save a finished job, waiting out a database outage so the job is not left running."""
    if error is not None:
        error = error.replace("\x00", "")  # Postgres text cannot hold NUL
    wait_out_outage(
        lambda: finish_job(job_id, status=status, payload=payload, error=error), f"job {job_id}"
    )


def wait_out_outage(save: Callable[[], None], what: str) -> None:
    """Call ``save`` until the database answers. For the worker thread only."""
    while True:
        try:
            save()
            return
        except OperationalError as exc:
            logger.error("Could not save %s: database unavailable, retrying", what)
            if _stop.wait(SAVE_RETRY_SECONDS):
                raise WorkerStopping from exc


def run_once() -> bool:
    job = claim_due_job()
    if job is None:
        return False
    bind_job(str(job.id))
    try:
        logger.info("Job started")
        handler = get_handler(job.type)
        if handler is None:
            save_outcome(
                job.id,
                status=STATUS_FAILED,
                payload=None,
                error=f"unknown job type: {job.type}",
            )
            return True
        try:
            result = handler(dict(job.payload or {}))
        except WorkerStopping:
            raise
        except Exception as exc:  # noqa: BLE001 - persist the failure on the job row
            save_outcome(job.id, status=STATUS_FAILED, payload=None, error=redact_text(str(exc)))
            logger.info("Job failed")
            return True
        try:
            save_outcome(job.id, status=STATUS_SUCCEEDED, payload=result, error=None)
        except WorkerStopping:
            raise
        except Exception as exc:  # noqa: BLE001 - the result itself cannot be stored
            save_outcome(
                job.id,
                status=STATUS_FAILED,
                payload=None,
                error=f"could not save job result: {type(exc).__name__}",
            )
        else:
            logger.info("Job finished")
        return True
    finally:
        clear_context()


def _loop() -> None:
    recover = False
    while not _stop.is_set():
        try:
            if recover:
                # Nothing is in flight here, so a running row is one this loop lost.
                requeue_interrupted_jobs()
                recover = False
            from app.jobs.connector_jobs import enqueue_connect_jobs, enqueue_due_jobs, recover_connector_runs

            recover_connector_runs()
            enqueue_due_jobs()
            enqueue_connect_jobs()
            ran = run_once()
        except Exception as exc:  # noqa: BLE001 - the loop must outlive any one failure
            # Only the type: database errors carry the job payload in their message.
            logger.error("Job worker error: %s", type(exc).__name__)
            recover = True
            ran = False
        if not ran:
            _stop.wait(POLL_INTERVAL_SECONDS)


def start_worker() -> None:
    global _thread
    with _lock:
        if worker_running():
            return
        requeue_interrupted_jobs()
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="job-worker", daemon=True)
        _thread.start()


def stop_worker() -> None:
    global _thread
    with _lock:
        _stop.set()
        thread = _thread
        _thread = None
    if thread is not None:
        thread.join(timeout=5)
