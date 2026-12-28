from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Select, select

from app.auth.scopes import check_new_integration, current_api_key, require_integration, require_permission
from app.db import get_session_factory
from app.idempotency import require_idempotency
from app.integrations.activity import router as activity_router
from app.integrations.delete import refuse_if_deleting, request_delete
from app.integrations.models import Integration
from app.integrations.status import pause_integration, resume_integration
from app.integrations.store import (
    get_integration,
    save_integration,
    serialize_integration,
    test_saved_integration,
    update_integration,
)
from app.jobs.connector_jobs import start_sync
from app.jobs.models import SyncRun
from app.logging import set_integration_id
from app.pagination import ListPage, PageParams, paginate

router = APIRouter(prefix="/integrations")
router.include_router(activity_router)


def integrations_query(
    request: Request,
    *,
    connector: str | None = None,
    status: str | None = None,
) -> Select[Integration]:
    query = select(Integration)
    api_key = current_api_key(request)
    if api_key is not None:
        reach = api_key.scopes["integrations"]
        if isinstance(reach, list):
            ids = [UUID(item) for item in reach]
            query = query.where(Integration.id.in_(ids))
        elif reach != "all":
            query = query.where(Integration.connector_slug == reach)
    if connector is not None:
        query = query.where(Integration.connector_slug == connector)
    if status is not None:
        query = query.where(Integration.status == status)
    return query


class IntegrationSaveRequest(BaseModel):
    connector_slug: str
    settings: dict[str, Any] = Field(default_factory=dict)
    name: str | None = None
    draft: bool = False


class IntegrationPatchRequest(BaseModel):
    name: str | None = None
    settings: dict[str, Any] | None = None
    connector_slug: str | None = None
    draft: bool = False


class IntegrationSyncRequest(BaseModel):
    resource: str
    mode: str


@router.get("", dependencies=[Depends(require_permission("read"))])
def list_integrations(
    request: Request,
    page: PageParams,
    connector: str | None = None,
    status: str | None = None,
) -> ListPage:
    """Return the newest matching integrations first. Secrets are hidden."""

    with get_session_factory()() as session:
        return paginate(
            session,
            integrations_query(request, connector=connector, status=status),
            page,
            sort=Integration.created_at,
            row_id=Integration.id,
            serialize=lambda integration: serialize_integration(integration),
        )


@router.post(
    "",
    dependencies=[Depends(require_permission("manage")), Depends(require_idempotency)],
)
def create_integration(body: IntegrationSaveRequest, request: Request) -> dict[str, Any]:
    check_new_integration(request, body.connector_slug)
    integration, result = save_integration(
        body.connector_slug,
        body.settings,
        name=body.name,
        draft=body.draft,
    )
    request.state.integration_id = integration.id
    set_integration_id(str(integration.id))
    return serialize_integration(integration, test=result)


def serialize_sync_run(run: SyncRun) -> dict[str, Any]:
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
        "created_at": run.created_at.isoformat(),
    }


@router.get("/{integration_id}", dependencies=[Depends(require_integration("read"))])
def read_integration(integration_id: UUID) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    return serialize_integration(get_integration(integration_id))


@router.get("/{integration_id}/sync-runs", dependencies=[Depends(require_integration("read"))])
def list_sync_runs(integration_id: UUID, page: PageParams) -> ListPage:
    """Return this integration's sync runs, newest first."""

    set_integration_id(str(integration_id))
    get_integration(integration_id)
    with get_session_factory()() as session:
        return paginate(
            session,
            select(SyncRun).where(SyncRun.integration_id == integration_id),
            page,
            sort=SyncRun.created_at,
            row_id=SyncRun.id,
            serialize=serialize_sync_run,
        )


@router.patch(
    "/{integration_id}",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
)
def change_integration(integration_id: UUID, body: IntegrationPatchRequest) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    integration, result = update_integration(
        integration_id,
        name=body.name,
        settings=body.settings,
        connector_slug=body.connector_slug,
        draft=body.draft,
    )
    if body.settings is not None:
        return serialize_integration(integration, test=result)
    return serialize_integration(integration)


@router.post(
    "/{integration_id}/test",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
)
def test_integration(integration_id: UUID) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    return test_saved_integration(integration_id)


@router.post(
    "/{integration_id}/sync",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
)
def sync_integration(integration_id: UUID, body: IntegrationSyncRequest) -> JSONResponse:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    run = start_sync(integration_id, body.resource, body.mode)
    return JSONResponse({"run_id": str(run.id)}, status_code=202)


@router.post(
    "/{integration_id}/pause",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
)
def pause(integration_id: UUID) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    return serialize_integration(pause_integration(integration_id))


@router.post(
    "/{integration_id}/resume",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
)
def resume(integration_id: UUID) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    return serialize_integration(resume_integration(integration_id))


@router.delete(
    "/{integration_id}",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
)
def delete_integration(integration_id: UUID) -> JSONResponse:
    set_integration_id(str(integration_id))
    return JSONResponse(request_delete(integration_id), status_code=202)


@router.post(
    "/{integration_id}/connect",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
)
def connect_integration(integration_id: UUID, request: Request) -> dict[str, str | None]:
    from app.auth.scopes import current_user_id
    from app.oauth import start_connect

    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    return start_connect(integration_id, current_user_id(request))
