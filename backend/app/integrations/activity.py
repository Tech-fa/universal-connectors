"""List one integration's status history, sync runs, and API calls."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.auth.scopes import require_integration
from app.call_log.models import ApiCall
from app.call_log.routes import serialize_call
from app.db import get_session_factory
from app.integrations.models import IntegrationStatusHistory
from app.integrations.store import get_integration
from app.jobs.models import RUN_FAILED, SyncRun
from app.logging import set_integration_id
from app.pagination import ListPage, PageParams, paginate

router = APIRouter()

ActivityKind = Literal["status", "runs", "calls"]
FAILED_RUN_HINT = "Correct the integration, then wait for the next scheduled run or sync now."


def serialize_status(row: IntegrationStatusHistory) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "old_status": row.old_status,
        "new_status": row.new_status,
        "reason": row.reason,
        "fix_hint": row.fix_hint,
        "changed_at": row.changed_at.isoformat(),
    }


def serialize_run(run: SyncRun) -> dict[str, Any]:
    return {
        "id": str(run.id),
        "job_type": run.job_type,
        "resource": run.resource,
        "mode": run.mode,
        "status": run.status,
        "attempt": run.attempt,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "ended_at": run.ended_at.isoformat() if run.ended_at else None,
        "records_added": run.records_added,
        "records_updated": run.records_updated,
        "records_deleted": run.records_deleted,
        "error": run.error,
        "hint": FAILED_RUN_HINT if run.status == RUN_FAILED else None,
        "created_at": run.created_at.isoformat(),
    }


@router.get("/{integration_id}/activity", dependencies=[Depends(require_integration("read"))])
def list_activity(
    integration_id: UUID,
    page: PageParams,
    kind: Annotated[ActivityKind, Query(description="status, runs or calls.")],
    errors: Annotated[bool, Query(description="When true, only error rows.")] = False,
) -> ListPage:
    """Return this integration's activity of one kind, newest first."""

    set_integration_id(str(integration_id))
    get_integration(integration_id)
    with get_session_factory()() as session:
        if kind == "status":
            status_query = select(IntegrationStatusHistory).where(
                IntegrationStatusHistory.integration_id == integration_id
            )
            if errors:
                status_query = status_query.where(IntegrationStatusHistory.new_status == "error")
            return paginate(
                session,
                status_query,
                page,
                sort=IntegrationStatusHistory.changed_at,
                row_id=IntegrationStatusHistory.id,
                serialize=serialize_status,
            )
        if kind == "runs":
            run_query = select(SyncRun).where(SyncRun.integration_id == integration_id)
            if errors:
                run_query = run_query.where(SyncRun.status == RUN_FAILED)
            return paginate(
                session,
                run_query,
                page,
                sort=SyncRun.created_at,
                row_id=SyncRun.id,
                serialize=serialize_run,
            )
        call_query = select(ApiCall).where(ApiCall.integration_id == integration_id)
        if errors:
            call_query = call_query.where(ApiCall.status >= 400)
        return paginate(
            session,
            call_query,
            page,
            sort=ApiCall.time,
            row_id=ApiCall.id,
            serialize=serialize_call,
        )
