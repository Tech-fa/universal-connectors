"""List one integration's status history, sync runs, and API calls."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth.scopes import IntegrationId, require_integration
from app.call_log.models import ApiCall
from app.call_log.routes import CallOut, serialize_call
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.integrations.models import IntegrationStatusHistory
from app.integrations.status import STATUSES
from app.integrations.store import get_integration
from app.jobs.connector_jobs import progress_counts
from app.jobs.models import RUN_FAILED, RUN_QUEUED, RUN_RUNNING, RUN_SUCCEEDED, SyncRun
from app.logging import set_integration_id
from app.pagination import ListPage, PageOf, PageParams, paginate

router = APIRouter(tags=["Integrations"])

ActivityKind = Literal["status", "runs", "calls"]
FAILED_RUN_HINT = "Correct the integration, then wait for the next scheduled run or sync now."


class StatusChangeOut(BaseModel):
    id: UUID = Field(
        description="The id of this status change.",
        examples=["a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"],
    )
    old_status: str | None = Field(
        description="The status before this change. Null when the integration was first saved.",
        examples=["active"],
        json_schema_extra={"enum": [*STATUSES, None]},
    )
    new_status: str = Field(
        description="The status after this change.",
        examples=["error"],
        json_schema_extra={"enum": list(STATUSES)},
    )
    reason: str = Field(
        description="Why the status changed.",
        examples=["The connection test failed."],
    )
    fix_hint: str | None = Field(
        description="What to do about this change. Null when there is no advice.",
        examples=["Correct the saved settings and run the test again."],
    )
    changed_at: datetime = Field(
        description="When the status changed.",
        examples=["2026-01-02T03:04:05+00:00"],
    )


class ActivityRunOut(BaseModel):
    id: UUID = Field(
        description="The id of the run: the `run_id` that starting a sync returned.",
        examples=["4a5b6c7d-8e9f-4a0b-9c1d-2e3f4a5b6c7d"],
    )
    job_type: str = Field(description="The job of the connector that ran.", examples=["mailbox.sync_messages"])
    resource: str | None = Field(
        description="The kind of record that was synced. Null for a job that is not about one kind.",
        examples=["message"],
    )
    mode: str = Field(
        description="`incremental` gets what changed since the last sync. `full` reads everything again.",
        examples=["incremental"],
        json_schema_extra={"enum": ["incremental", "full"]},
    )
    status: str = Field(
        description="`queued`: waiting to start. `running`: at work. `succeeded` or `failed`: finished.",
        examples=["failed"],
        json_schema_extra={"enum": [RUN_QUEUED, RUN_RUNNING, RUN_SUCCEEDED, RUN_FAILED]},
    )
    attempt: int = Field(
        description="1 for the first try. A failed run is tried again as a new run with a higher number.",
        examples=[1],
    )
    started_at: datetime | None = Field(
        description="When it started. Null while it waits.",
        examples=["2026-01-02T03:59:00+00:00"],
    )
    ended_at: datetime | None = Field(
        description="When it finished. Null before that.",
        examples=["2026-01-02T04:00:00+00:00"],
    )
    records_added: int = Field(description="How many records it added.", examples=[3])
    records_updated: int = Field(description="How many records it changed.", examples=[2])
    records_deleted: int = Field(description="How many records it marked as deleted.", examples=[1])
    error: str | None = Field(
        description="Why it failed. Null when it did not fail.",
        examples=["The provider did not answer."],
    )
    hint: str | None = Field(
        description="What to do about a failed run. Null when the run did not fail.",
        examples=[FAILED_RUN_HINT],
    )
    created_at: datetime = Field(
        description="When it was queued.",
        examples=["2026-01-02T03:58:59+00:00"],
    )
    progress_done: int | None = Field(
        None,
        description="How many items this run has stored so far. Null when the job does not report progress.",
        examples=[12],
    )
    progress_total: int | None = Field(
        None,
        description="How many items this run expects to store. Null when the job does not report progress.",
        examples=[50],
    )


STATUS_EXAMPLE = {
    "id": "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",
    "old_status": "active",
    "new_status": "error",
    "reason": "The connection test failed.",
    "fix_hint": "Correct the saved settings and run the test again.",
    "changed_at": "2026-01-02T03:04:05+00:00",
}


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
    progress = progress_counts(run.integration_id, run.resource)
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
        "progress_done": progress[0],
        "progress_total": progress[1],
    }


@router.get(
    "/{integration_id}/activity",
    dependencies=[Depends(require_integration("read"))],
    **endpoint_docs(
        summary="List an integration's activity",
        what="Returns one integration's status changes, sync runs, or API calls, newest first."
        " `kind` chooses which list. `errors=true` keeps only status changes to `error`,"
        " failed runs, and calls whose HTTP status is 400 or higher.",
        when="Use it to see what happened to an integration and when, after a failure or a sync.",
        side_effects="None. It only reads. This call is logged too.",
        errors={"integration_not_found": "No integration has this id."},
        response=PageOf[StatusChangeOut | ActivityRunOut | CallOut],
        response_example={"items": [STATUS_EXAMPLE], "next_cursor": None},
    ),
)
def list_activity(
    integration_id: IntegrationId,
    page: PageParams,
    kind: Annotated[
        ActivityKind,
        Query(
            description="Which activity to return: `status`, `runs` or `calls`.",
            examples=["status"],
        ),
    ],
    errors: Annotated[
        bool,
        Query(
            description="When true, return only error rows of that kind.",
            examples=[False],
        ),
    ] = False,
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
