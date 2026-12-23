from __future__ import annotations

import threading

from sqlalchemy import select, update

from app.db import get_session_factory
from app.jobs import handlers as _handlers  # noqa: F401  # registers built-in job types
from app.jobs.handlers import get_handler
from app.jobs.models import STATUS_FAILED, STATUS_QUEUED, STATUS_RUNNING, STATUS_SUCCEEDED, Job
from app.jobs.queue import utcnow

POLL_INTERVAL_SECONDS = 0.25

_stop = threading.Event()
_thread: threading.Thread | None = None
_running = False
_lock = threading.Lock()


def worker_running() -> bool:
    return _running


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
        session.refresh(job)
        session.expunge(job)
        return job
    finally:
        session.close()


def finish_job(job_id: object, *, status: str, payload: dict | None, error: str | None) -> None:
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


def run_once() -> bool:
    job = claim_due_job()
    if job is None:
        return False
    handler = get_handler(job.type)
    if handler is None:
        finish_job(
            job.id,
            status=STATUS_FAILED,
            payload=None,
            error=f"unknown job type: {job.type}",
        )
        return True
    try:
        result = handler(dict(job.payload or {}))
        finish_job(
            job.id,
            status=STATUS_SUCCEEDED,
            payload=result if result is not None else dict(job.payload or {}),
            error=None,
        )
    except Exception as exc:  # noqa: BLE001 - persist the failure on the job row
        finish_job(
            job.id,
            status=STATUS_FAILED,
            payload=None,
            error=str(exc),
        )
    return True


def _loop() -> None:
    while not _stop.is_set():
        try:
            ran = run_once()
        except Exception:
            ran = False
        if not ran:
            _stop.wait(POLL_INTERVAL_SECONDS)


def start_worker() -> None:
    global _thread, _running
    with _lock:
        if _running:
            return
        requeue_interrupted_jobs()
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="job-worker", daemon=True)
        _thread.start()
        _running = True


def stop_worker() -> None:
    global _thread, _running
    with _lock:
        _stop.set()
        thread = _thread
        _thread = None
        _running = False
    if thread is not None:
        thread.join(timeout=5)
