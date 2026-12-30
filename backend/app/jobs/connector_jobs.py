"""Run connector jobs: record each try, retry failures, and keep sync progress."""

from __future__ import annotations

import logging
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.connectors.base import ConnectorJob, parse_schedule
from app.connectors.registry import LoadedConnector, enabled_connectors, get_enabled
from app.db import get_session_factory
from app.errors import ApiError
from app.integrations.models import Integration
from app.integrations.status import set_status
from app.jobs.handlers import register_handler
from app.jobs.models import (
    ACTIVE_RUN_STATUSES,
    RUN_FAILED,
    RUN_QUEUED,
    RUN_RUNNING,
    RUN_SUCCEEDED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    Job,
    SyncRun,
    SyncState,
)
from app.jobs.queue import utcnow
from app.kit.context import set_vault_integration
from app.kit.errors import RateLimitError
from app.logging import note_enqueued_job, redact_text, set_integration_id
from app.store.records import live_external_ids, soft_delete_many, upsert_many
from app.store.tracking import begin_tracking, current_tracker, end_tracking
from app.vault import decrypt_integration_settings

logger = logging.getLogger(__name__)

MAX_TRIES = 5
RETRY_WAITS_SECONDS = (60, 120, 240, 480)
RUNNABLE_STATUSES = frozenset({"active", "error"})
MODE_FOR_KIND = {"backfill": "full", "incremental": "incremental", "subscription_renewal": "incremental"}

_current_job: ContextVar[ConnectorJobContext | None] = ContextVar("connector_job", default=None)
_registered_types: set[str] = set()


@dataclass(frozen=True)
class ConnectorJobContext:
    """The connector job that is running now."""

    run_id: uuid.UUID
    integration_id: uuid.UUID
    connector_slug: str
    job_type: str
    resource: str | None
    mode: str
    settings: dict[str, Any]


def current_job() -> ConnectorJobContext:
    context = _current_job.get()
    if context is None:
        raise RuntimeError("No connector job is running")
    return context


def register_connector_jobs() -> None:
    """Register a worker handler for every enabled connector job."""

    for connector in enabled_connectors():
        for job in connector.jobs:
            if job.type in _registered_types:
                continue
            register_handler(job.type, _handler_for(job.type))
            _registered_types.add(job.type)


def enqueue_due_jobs() -> None:
    """Queue scheduled connector jobs whose interval has passed."""

    now = utcnow()
    due: list[tuple[uuid.UUID, ConnectorJob, str]] = []
    session = get_session_factory()()
    try:
        # Autocommit so the poll does not sit idle in a transaction.
        session.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        integrations = session.scalars(
            select(Integration).where(Integration.status.in_(tuple(RUNNABLE_STATUSES)))
        ).all()
        for integration in integrations:
            if _paused_until(integration, now) is not None:
                continue
            connector = get_enabled(integration.connector_slug)
            if connector is None:
                continue
            for job in connector.jobs:
                interval = parse_schedule(job.schedule)
                if interval is None:
                    continue
                if _active_run(session, integration.id, job.type) is not None:
                    continue
                last = _last_finished_run(session, integration.id, job.type)
                anchor = last.ended_at if last is not None and last.ended_at is not None else integration.updated_at
                if anchor + timedelta(seconds=interval) <= now:
                    mode = "full" if job.kind == "backfill" else "incremental"
                    due.append((integration.id, job, mode))
    finally:
        session.close()
    for integration_id, job, mode in due:
        try:
            start_run(integration_id, job, mode=mode, resource=job.resource)
        except ApiError:
            continue


def enqueue_connect_jobs() -> None:
    """Queue each connect-triggered job once, after the integration is active."""

    now = utcnow()
    due: list[tuple[uuid.UUID, ConnectorJob, str]] = []
    session = get_session_factory()()
    try:
        session.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        integrations = session.scalars(
            select(Integration).where(Integration.status.in_(tuple(RUNNABLE_STATUSES)))
        ).all()
        for integration in integrations:
            if _paused_until(integration, now) is not None:
                continue
            connector = get_enabled(integration.connector_slug)
            if connector is None:
                continue
            for job in connector.jobs:
                if job.trigger != "connect":
                    continue
                if _active_run(session, integration.id, job.type) is not None:
                    continue
                if _last_finished_run(session, integration.id, job.type) is not None:
                    continue
                mode = "full" if job.kind == "backfill" else "incremental"
                due.append((integration.id, job, mode))
    finally:
        session.close()
    for integration_id, job, mode in due:
        try:
            start_run(integration_id, job, mode=mode, resource=job.resource)
        except ApiError:
            continue


def start_sync(integration_id: uuid.UUID, resource: str, mode: str) -> SyncRun:
    """Queue a sync now or a full resync. Answers with the queued run."""

    if mode not in {"incremental", "full"}:
        raise ApiError(
            "invalid_request",
            "mode must be incremental or full.",
            hint="Send mode incremental to sync now, or full to resync from scratch.",
        )
    integration = _load_integration(integration_id)
    if integration.status not in RUNNABLE_STATUSES:
        if integration.status == "paused":
            raise ApiError("integration_paused")
        if integration.status in {"draft", "connecting"}:
            raise ApiError("integration_not_ready")
        if integration.status == "disconnected":
            raise ApiError("integration_disconnected")
        raise ApiError(
            "conflict",
            "This integration cannot run a sync.",
            hint="Wait until the integration is active, then try again.",
        )
    connector = get_enabled(integration.connector_slug)
    if connector is None:
        raise ApiError("connector_not_found")
    declared = {item.name for item in connector.resource_types}
    if resource not in declared:
        raise ApiError(
            "invalid_request",
            f"The resource {resource} is not declared by this connector.",
            hint="Send a resource name from the connector declaration.",
        )
    job = _job_for_sync(connector, resource, mode)
    if job is None:
        raise ApiError(
            "invalid_request",
            "This connector has no job for that resource and mode.",
            hint="Declare a matching backfill job for a full resync, or an incremental job for sync now.",
        )
    return start_run(integration.id, job, mode=mode, resource=resource)


def start_run(
    integration_id: uuid.UUID,
    job: ConnectorJob,
    *,
    mode: str,
    resource: str | None,
    attempt: int = 1,
    run_at: datetime | None = None,
) -> SyncRun:
    now = utcnow()
    with get_session_factory().begin() as session:
        integration = session.get(Integration, integration_id)
        if integration is None:
            raise ApiError("integration_not_found")
        if integration.status == "deleting":
            raise ApiError("integration_deleting")
        existing = _active_run(session, integration_id, job.type)
        if existing is not None:
            raise ApiError(
                "conflict",
                "This job is already running for the integration.",
                hint="Wait for the current run to finish, then try again.",
            )
        when = run_at or now
        paused_until = _paused_until(integration, now)
        if paused_until is not None and paused_until > when:
            when = paused_until
        run = SyncRun(
            id=uuid.uuid4(),
            integration_id=integration_id,
            job_type=job.type,
            resource=resource or job.resource,
            mode=mode,
            status=RUN_QUEUED,
            attempt=attempt,
            started_at=None,
            ended_at=None,
            records_added=0,
            records_updated=0,
            records_deleted=0,
            error=None,
            job_id=None,
            created_at=now,
        )
        session.add(run)
        try:
            session.flush()
        except IntegrityError as exc:
            raise ApiError(
                "conflict",
                "This job is already running for the integration.",
                hint="Wait for the current run to finish, then try again.",
            ) from exc
        worker_job = _worker_job(
            job.type,
            {
                "run_id": str(run.id),
                "integration_id": str(integration_id),
                "resource": resource or job.resource,
                "mode": mode,
                "attempt": attempt,
            },
            when,
            now,
        )
        session.add(worker_job)
        session.flush()
        run.job_id = worker_job.id
        session.flush()
        session.refresh(run)
        session.expunge(run)
        note_enqueued_job(str(worker_job.id))
        return run


def progress_counts(
    integration_id: uuid.UUID | str, resource: str | None
) -> tuple[int | None, int | None]:
    """Return done and total from the saved sync position, or nulls when none were saved."""

    if not resource:
        return None, None
    position = get_position(integration_id, resource)
    if not isinstance(position, dict):
        return None, None
    done = position.get("done")
    total = position.get("total")
    try:
        done_value = int(done) if done is not None else None
    except (TypeError, ValueError):
        done_value = None
    try:
        total_value = int(total) if total is not None else None
    except (TypeError, ValueError):
        total_value = None
    return done_value, total_value


def get_position(integration_id: uuid.UUID | str, resource: str) -> Any:
    integration_uuid = _as_uuid(integration_id)
    with get_session_factory()() as session:
        row = session.scalar(
            select(SyncState).where(
                SyncState.integration_id == integration_uuid,
                SyncState.resource == resource,
            )
        )
        if row is None:
            return None
        return row.position


def save_position(
    integration_id: uuid.UUID | str,
    resource: str,
    position: Any,
    *,
    session: Session | None = None,
) -> None:
    """Store the sync position. Call this only after the records are written."""

    integration_uuid = _as_uuid(integration_id)
    now = utcnow()
    payload = position if isinstance(position, dict) else {"value": position}

    def _write(db: Session) -> None:
        row = db.scalar(
            select(SyncState).where(
                SyncState.integration_id == integration_uuid,
                SyncState.resource == resource,
            )
        )
        if row is None:
            db.add(
                SyncState(
                    id=uuid.uuid4(),
                    integration_id=integration_uuid,
                    resource=resource,
                    position=payload,
                    updated_at=now,
                )
            )
        else:
            row.position = payload
            row.updated_at = now

    if session is not None:
        _write(session)
        return
    with get_session_factory().begin() as db:
        _write(db)


def commit_progress(
    integration_id: uuid.UUID | str,
    resource: str,
    position: Any,
    *,
    upserts: list[dict[str, Any]] | None = None,
    deletes: list[str] | None = None,
) -> None:
    """Write records and the sync position in one transaction."""

    with get_session_factory().begin() as session:
        if upserts:
            upsert_many(integration_id, resource, upserts, session=session)
        if deletes:
            soft_delete_many(integration_id, resource, deletes, session=session)
        save_position(integration_id, resource, position, session=session)


def _handler_for(job_type: str) -> Any:
    def handler(payload: dict[str, Any]) -> dict[str, Any] | None:
        return run_connector_job(job_type, payload)

    return handler


def run_connector_job(job_type: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    run_id = _payload_uuid(payload.get("run_id"))
    integration_id = _payload_uuid(payload.get("integration_id"))
    if run_id is None or integration_id is None:
        raise RuntimeError("connector job payload is missing run_id or integration_id")

    finished = _finished_run(run_id)
    if finished is not None:
        return {"ok": finished.status == RUN_SUCCEEDED, "already_finished": True}

    now = utcnow()
    integration = _load_integration(integration_id)
    set_integration_id(str(integration_id))
    if integration.status == "deleting":
        _finish_run(run_id, status=RUN_FAILED, error="The integration is being deleted.")
        return {"ok": False, "stopped": True}
    paused_until = _paused_until(integration, now)
    if paused_until is not None:
        _requeue_run(run_id, job_type, payload, paused_until)
        return {"deferred": True, "reason": "rate_limited"}
    if integration.status not in RUNNABLE_STATUSES:
        _requeue_run(run_id, job_type, payload, now + timedelta(minutes=1))
        return {"deferred": True, "reason": integration.status}

    connector = get_enabled(integration.connector_slug)
    job = _declared_job(connector, job_type) if connector is not None else None
    if job is None:
        _finish_run(run_id, status=RUN_FAILED, error=f"unknown connector job: {job_type}")
        raise RuntimeError(f"unknown connector job: {job_type}")

    if not _mark_running(run_id, now):
        finished = _finished_run(run_id)
        if finished is not None:
            return {"ok": finished.status == RUN_SUCCEEDED, "already_finished": True}
        return {"ok": False, "error": "sync run is gone"}
    settings = decrypt_integration_settings(
        integration.id,
        integration.settings,
        integration.connector_slug,
    )
    context = ConnectorJobContext(
        run_id=run_id,
        integration_id=integration.id,
        connector_slug=integration.connector_slug,
        job_type=job_type,
        resource=payload.get("resource") or job.resource,
        mode=str(payload.get("mode") or MODE_FOR_KIND.get(job.kind, "incremental")),
        settings=settings,
    )
    token = _current_job.set(context)
    set_vault_integration(integration.id)
    # Until a sync succeeded, every record is new, whatever the kind of the job.
    full_load = context.mode == "full" or job.kind == "backfill" or integration.last_sync_at is None
    tracker = begin_tracking(full_load=full_load)
    try:
        result = job.handler(dict(payload))
        if context.mode == "full" and context.resource:
            _delete_missing(integration.id, context.resource, tracker.seen)
            tracker = current_tracker() or tracker
        _finish_run(
            run_id,
            status=RUN_SUCCEEDED,
            added=tracker.added,
            updated=tracker.updated,
            deleted=tracker.deleted,
        )
        _after_success(integration.id)
        if isinstance(result, dict):
            return result
        return {"ok": True}
    except RateLimitError as exc:
        retry_at = exc.retry_at if exc.retry_at.tzinfo is not None else exc.retry_at.replace(tzinfo=now.tzinfo)
        _pause_jobs(integration.id, retry_at)
        error = redact_text(str(exc))
        _finish_run(
            run_id,
            status=RUN_FAILED,
            added=tracker.added,
            updated=tracker.updated,
            deleted=tracker.deleted,
            error=error,
        )
        if _still_runnable(integration.id):
            start_run(
                integration.id,
                job,
                mode=context.mode,
                resource=context.resource,
                attempt=int(payload.get("attempt") or 1),
            )
        return {"deferred": True, "reason": "rate_limited"}
    except Exception as exc:  # noqa: BLE001 - record the failure and retry
        error = redact_text(str(exc) or type(exc).__name__)
        attempt = int(payload.get("attempt") or 1)
        _finish_run(
            run_id,
            status=RUN_FAILED,
            added=tracker.added,
            updated=tracker.updated,
            deleted=tracker.deleted,
            error=error,
        )
        if attempt < MAX_TRIES and _still_runnable(integration.id):
            wait = RETRY_WAITS_SECONDS[attempt - 1]
            retry_at = utcnow() + timedelta(seconds=wait)
            _queue_retry(integration.id, job, context, attempt + 1, retry_at)
        else:
            _mark_integration_error(integration.id, error)
        return {"ok": False, "error": error}
    finally:
        end_tracking()
        _current_job.reset(token)
        set_vault_integration(None)


def _queue_retry(
    integration_id: uuid.UUID,
    job: ConnectorJob,
    context: ConnectorJobContext,
    attempt: int,
    retry_at: datetime,
) -> None:
    now = utcnow()
    try:
        with get_session_factory().begin() as session:
            run = SyncRun(
                id=uuid.uuid4(),
                integration_id=integration_id,
                job_type=job.type,
                resource=context.resource,
                mode=context.mode,
                status=RUN_QUEUED,
                attempt=attempt,
                started_at=None,
                ended_at=None,
                records_added=0,
                records_updated=0,
                records_deleted=0,
                error=None,
                job_id=None,
                created_at=now,
            )
            session.add(run)
            session.flush()
            worker_job = _worker_job(
                job.type,
                {
                    "run_id": str(run.id),
                    "integration_id": str(integration_id),
                    "resource": context.resource,
                    "mode": context.mode,
                    "attempt": attempt,
                },
                retry_at,
                now,
            )
            session.add(worker_job)
            session.flush()
            run.job_id = worker_job.id
            note_enqueued_job(str(worker_job.id))
    except IntegrityError:
        return


def _after_success(integration_id: uuid.UUID) -> None:
    now = utcnow()
    with get_session_factory().begin() as session:
        integration = session.get(Integration, integration_id)
        if integration is not None:
            integration.last_sync_at = now
            integration.updated_at = now
            if integration.jobs_paused_until is not None and integration.jobs_paused_until <= now:
                integration.jobs_paused_until = None
    try:
        integration = _load_integration(integration_id)
    except ApiError:
        return
    if integration.status == "deleting":
        return
    if integration.status == "error":
        set_status(
            integration_id,
            "active",
            reason="A sync run succeeded.",
            fix_hint="Use the integration.",
        )


def _delete_missing(integration_id: uuid.UUID, resource: str, seen: set[str]) -> None:
    live = live_external_ids(integration_id, resource)
    missing = [external_id for external_id in live if external_id not in seen]
    if missing:
        soft_delete_many(integration_id, resource, missing)


def _mark_running(run_id: uuid.UUID, now: datetime) -> bool:
    with get_session_factory().begin() as session:
        run = session.get(SyncRun, run_id)
        if run is None or run.status in {RUN_SUCCEEDED, RUN_FAILED}:
            return False
        run.status = RUN_RUNNING
        run.started_at = now
        return True


def _finish_run(
    run_id: uuid.UUID,
    *,
    status: str,
    added: int = 0,
    updated: int = 0,
    deleted: int = 0,
    error: str | None = None,
) -> None:
    now = utcnow()
    with get_session_factory().begin() as session:
        run = session.get(SyncRun, run_id)
        if run is None:
            return
        run.status = status
        run.ended_at = now
        run.records_added = added
        run.records_updated = updated
        run.records_deleted = deleted
        run.error = error


def _requeue_run(run_id: uuid.UUID, job_type: str, payload: dict[str, Any], run_at: datetime) -> None:
    now = utcnow()
    with get_session_factory().begin() as session:
        run = session.get(SyncRun, run_id)
        if run is None:
            return
        worker_job = _worker_job(job_type, payload, run_at, now)
        session.add(worker_job)
        session.flush()
        run.status = RUN_QUEUED
        run.started_at = None
        run.job_id = worker_job.id
        note_enqueued_job(str(worker_job.id))


def _pause_jobs(integration_id: uuid.UUID, retry_at: datetime) -> None:
    with get_session_factory().begin() as session:
        integration = session.get(Integration, integration_id)
        if integration is None:
            return
        current = integration.jobs_paused_until
        if current is None or retry_at > current:
            integration.jobs_paused_until = retry_at
        runs = session.scalars(
            select(SyncRun).where(
                SyncRun.integration_id == integration_id,
                SyncRun.status.in_(ACTIVE_RUN_STATUSES),
            )
        ).all()
        for run in runs:
            if run.job_id is None:
                continue
            worker_job = session.get(Job, run.job_id)
            if worker_job is not None and worker_job.run_at < retry_at:
                worker_job.run_at = retry_at
                worker_job.updated_at = utcnow()


def _mark_integration_error(integration_id: uuid.UUID, reason: str) -> None:
    try:
        set_status(
            integration_id,
            "error",
            reason=reason,
            fix_hint="Correct the integration, then wait for the next scheduled run or sync now.",
        )
    except ApiError:
        logger.info("Could not move integration %s to error", integration_id)


def _job_for_sync(connector: LoadedConnector, resource: str, mode: str) -> ConnectorJob | None:
    wanted = "backfill" if mode == "full" else "incremental"
    matching = [job for job in connector.jobs if job.resource == resource and job.kind == wanted]
    return matching[0] if matching else None


def _declared_job(connector: LoadedConnector | None, job_type: str) -> ConnectorJob | None:
    if connector is None:
        return None
    for job in connector.jobs:
        if job.type == job_type:
            return job
    return None


def _active_run(session: Session, integration_id: uuid.UUID, job_type: str) -> SyncRun | None:
    return session.scalars(
        select(SyncRun)
        .where(
            SyncRun.integration_id == integration_id,
            SyncRun.job_type == job_type,
            SyncRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .limit(1)
    ).first()


def _last_finished_run(session: Session, integration_id: uuid.UUID, job_type: str) -> SyncRun | None:
    return session.scalars(
        select(SyncRun)
        .where(
            SyncRun.integration_id == integration_id,
            SyncRun.job_type == job_type,
            SyncRun.status.in_((RUN_SUCCEEDED, RUN_FAILED)),
        )
        .order_by(SyncRun.ended_at.desc())
        .limit(1)
    ).first()


def _paused_until(integration: Integration, now: datetime) -> datetime | None:
    paused = integration.jobs_paused_until
    if paused is None:
        return None
    if paused.tzinfo is None and now.tzinfo is not None:
        paused = paused.replace(tzinfo=now.tzinfo)
    if paused > now:
        return paused
    return None


def _still_runnable(integration_id: uuid.UUID) -> bool:
    try:
        return _load_integration(integration_id).status in RUNNABLE_STATUSES
    except ApiError:
        return False


def _load_integration(integration_id: uuid.UUID) -> Integration:
    with get_session_factory()() as session:
        integration = session.get(Integration, integration_id)
        if integration is None:
            raise ApiError("integration_not_found")
        session.expunge(integration)
        return integration


def _payload_uuid(value: object) -> uuid.UUID | None:
    if value is None:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _worker_job(job_type: str, payload: dict[str, Any], run_at: datetime, now: datetime) -> Job:
    return Job(
        id=uuid.uuid4(),
        type=job_type,
        payload=dict(payload),
        status=STATUS_QUEUED,
        run_at=run_at,
        attempts=0,
        last_error=None,
        created_at=now,
        updated_at=now,
    )


def _finished_run(run_id: uuid.UUID) -> SyncRun | None:
    with get_session_factory()() as session:
        run = session.get(SyncRun, run_id)
        if run is None or run.status not in {RUN_SUCCEEDED, RUN_FAILED}:
            return None
        session.expunge(run)
        return run


def recover_connector_runs() -> None:
    """Put lost connector runs back on the queue so unattended syncs can finish."""

    now = utcnow()
    queued: list[SyncRun] = []
    running: list[SyncRun] = []
    failed: list[SyncRun] = []
    session = get_session_factory()()
    try:
        session.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        queued = list(session.scalars(select(SyncRun).where(SyncRun.status == RUN_QUEUED)).all())
        running = list(session.scalars(select(SyncRun).where(SyncRun.status == RUN_RUNNING)).all())
        later = aliased(SyncRun)
        failed = list(
            session.scalars(
                select(SyncRun).where(
                    SyncRun.status == RUN_FAILED,
                    ~exists(
                        select(later.id).where(
                            later.integration_id == SyncRun.integration_id,
                            later.job_type == SyncRun.job_type,
                            later.created_at > SyncRun.created_at,
                        )
                    ),
                )
            ).all()
        )
        for run in queued + running + failed:
            session.expunge(run)
    finally:
        session.close()

    for run in queued:
        if _worker_job_is_live(run.job_id):
            continue
        if not _still_runnable(run.integration_id):
            continue
        _reattach_worker_job(run, now)

    for run in running:
        if _worker_job_is_live(run.job_id):
            continue
        if not _still_runnable(run.integration_id):
            continue
        _requeue_lost_running_run(run, now)

    for run in failed:
        _recover_failed_run(run, now)


def _worker_job_is_live(job_id: uuid.UUID | None) -> bool:
    if job_id is None:
        return False
    with get_session_factory()() as session:
        job = session.get(Job, job_id)
        return job is not None and job.status in {STATUS_QUEUED, STATUS_RUNNING}


def _reattach_worker_job(run: SyncRun, now: datetime) -> None:
    with get_session_factory().begin() as session:
        stored = session.get(SyncRun, run.id)
        if stored is None or stored.status != RUN_QUEUED:
            return
        if stored.job_id is not None:
            job = session.get(Job, stored.job_id)
            if job is not None and job.status in {STATUS_QUEUED, STATUS_RUNNING}:
                return
        worker_job = _worker_job(
            stored.job_type,
            {
                "run_id": str(stored.id),
                "integration_id": str(stored.integration_id),
                "resource": stored.resource,
                "mode": stored.mode,
                "attempt": stored.attempt,
            },
            now,
            now,
        )
        session.add(worker_job)
        session.flush()
        stored.job_id = worker_job.id
        note_enqueued_job(str(worker_job.id))


def _requeue_lost_running_run(run: SyncRun, now: datetime) -> None:
    with get_session_factory().begin() as session:
        stored = session.get(SyncRun, run.id)
        if stored is None or stored.status != RUN_RUNNING:
            return
        if stored.job_id is not None:
            job = session.get(Job, stored.job_id)
            if job is not None and job.status in {STATUS_QUEUED, STATUS_RUNNING}:
                return
        stored.status = RUN_QUEUED
        stored.started_at = None
        session.flush()
    _reattach_worker_job(run, now)


def _recover_failed_run(run: SyncRun, now: datetime) -> None:
    with get_session_factory()() as session:
        if _active_run(session, run.integration_id, run.job_type) is not None:
            return
        later = session.scalars(
            select(SyncRun)
            .where(
                SyncRun.integration_id == run.integration_id,
                SyncRun.job_type == run.job_type,
                SyncRun.created_at > run.created_at,
            )
            .limit(1)
        ).first()
        if later is not None:
            return
    try:
        integration = _load_integration(run.integration_id)
    except ApiError:
        return
    if integration.status == "deleting" or integration.status not in RUNNABLE_STATUSES:
        return
    connector = get_enabled(integration.connector_slug)
    job = _declared_job(connector, run.job_type)
    if job is None:
        return
    paused_until = _paused_until(integration, now)
    if paused_until is not None:
        try:
            start_run(
                run.integration_id,
                job,
                mode=run.mode,
                resource=run.resource,
                attempt=run.attempt,
                run_at=paused_until,
            )
        except ApiError:
            return
        return
    if _rate_limited_failure(integration, run):
        try:
            start_run(
                run.integration_id,
                job,
                mode=run.mode,
                resource=run.resource,
                attempt=run.attempt,
            )
        except ApiError:
            return
        return
    if run.attempt < MAX_TRIES:
        wait = RETRY_WAITS_SECONDS[run.attempt - 1]
        ended = run.ended_at or now
        if ended.tzinfo is None:
            ended = ended.replace(tzinfo=now.tzinfo)
        retry_at = ended + timedelta(seconds=wait)
        if retry_at < now:
            retry_at = now
        context = ConnectorJobContext(
            run_id=run.id,
            integration_id=run.integration_id,
            connector_slug=integration.connector_slug,
            job_type=run.job_type,
            resource=run.resource,
            mode=run.mode,
            settings={},
        )
        try:
            _queue_retry(run.integration_id, job, context, run.attempt + 1, retry_at)
        except IntegrityError:
            return
        return
    if integration.status != "error":
        _mark_integration_error(run.integration_id, run.error or "The connector job failed.")


def _rate_limited_failure(integration: Integration, run: SyncRun) -> bool:
    paused = integration.jobs_paused_until
    ended = run.ended_at
    if paused is None or ended is None:
        return False
    if ended.tzinfo is None and paused.tzinfo is not None:
        ended = ended.replace(tzinfo=paused.tzinfo)
    if paused.tzinfo is None and ended.tzinfo is not None:
        paused = paused.replace(tzinfo=ended.tzinfo)
    return ended <= paused
