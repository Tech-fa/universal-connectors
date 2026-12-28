from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Select, select

from app.auth.scopes import (
    IntegrationId,
    check_new_integration,
    current_api_key,
    require_integration,
    require_permission,
)
from app.connectors.connection import ConnectionTestResult
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.idempotency import require_idempotency
from app.integrations.delete import refuse_if_deleting, request_delete
from app.integrations.models import Integration
from app.integrations.status import STATUSES, pause_integration, resume_integration
from app.integrations.store import (
    MAX_NAME_LENGTH,
    get_integration,
    save_integration,
    serialize_integration,
    test_saved_integration,
    update_integration,
)
from app.jobs.connector_jobs import start_sync
from app.jobs.models import RUN_FAILED, RUN_QUEUED, RUN_RUNNING, RUN_SUCCEEDED, SyncRun
from app.logging import set_integration_id
from app.pagination import ListPage, PageOf, PageParams, paginate

router = APIRouter(prefix="/integrations", tags=["Integrations"])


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


SETTINGS_TEXT = "The form of the connector: `form_schema` of `GET /api/connectors/{slug}` says which keys it takes."
SETTINGS_EXAMPLE = {"account_name": "acme", "api_token": "made-up-token-1234", "region": "us"}
INTEGRATION_EXAMPLE: dict[str, Any] = {
    "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
    "connector_slug": "mailbox",
    "name": "Support mailbox",
    "status": "active",
    "settings": {"account_name": "acme", "api_token": {"set": True, "last4": "1234"}, "region": "us"},
    "created_at": "2026-01-02T03:04:05+00:00",
    "updated_at": "2026-01-02T03:04:05+00:00",
    "last_sync_at": "2026-01-02T04:00:00+00:00",
    "last_error": None,
    "last_error_hint": None,
    "last_test": {"ok": True},
}


class IntegrationSaveRequest(BaseModel):
    connector_slug: str = Field(
        description="The `slug` of the connector, from `GET /api/connectors`. It cannot be changed later.",
        examples=["mailbox"],
    )
    settings: dict[str, Any] = Field(default_factory=dict, description=SETTINGS_TEXT, examples=[SETTINGS_EXAMPLE])
    name: str | None = Field(
        None,
        description="A name to recognise the integration by. The name of the connector when left out.",
        examples=["Support mailbox"],
        json_schema_extra={"maxLength": MAX_NAME_LENGTH},
    )
    draft: bool = Field(
        False,
        description="True saves a form that still misses required fields. It is not tested and cannot be used yet.",
        examples=[False],
    )


class IntegrationPatchRequest(BaseModel):
    name: str | None = Field(
        None,
        description="The new name. Leave out to keep it.",
        examples=["Sales mailbox"],
        json_schema_extra={"maxLength": MAX_NAME_LENGTH},
    )
    settings: dict[str, Any] | None = Field(
        None,
        description=f"The keys to change. A key that is left out keeps its value. {SETTINGS_TEXT} For a secret, an"
        " empty text or the `{set, last4}` object keeps the value, and null clears it.",
        examples=[{"region": "eu"}],
    )
    connector_slug: str | None = Field(
        None, description="Leave it out. Only the current connector is accepted.", examples=["mailbox"]
    )
    draft: bool = Field(
        False,
        description="True saves without the required fields and without a test. Only for an integration that is"
        " still a draft.",
        examples=[False],
    )


class IntegrationSyncRequest(BaseModel):
    resource: str = Field(
        description="The kind of record to sync: a `resource` of `GET /{slug}-integration/{integration_id}"
        "/records/{resource}`.",
        examples=["message"],
    )
    mode: str = Field(
        description="`incremental` gets what changed since the last sync. `full` reads everything again, and marks"
        " records that no longer exist at the provider as deleted.",
        examples=["incremental"],
        json_schema_extra={"enum": ["incremental", "full"]},
    )


class IntegrationOut(BaseModel):
    id: UUID = Field(
        description="The id of the integration. It never changes, also when the account is connected again.",
        examples=["7c9e6679-7425-40de-944b-e07fc1f90ae7"],
    )
    connector_slug: str = Field(
        description="The connector. The paths of this integration start with `/{connector_slug}-integration/{id}/`.",
        examples=["mailbox"],
    )
    name: str = Field(description="The name an admin gave it.", examples=["Support mailbox"])
    status: str = Field(
        description="`active`: ready to use. `error`: the last test or sync failed, but calls still run. `draft`:"
        " the form is not complete. `connecting`: a person must connect the account. `paused`: stopped by an admin."
        " `disconnected`: the provider ended the access. `deleting`: being deleted.",
        examples=["active"],
        json_schema_extra={"enum": list(STATUSES)},
    )
    settings: dict[str, Any] = Field(
        description="The saved form. A secret is shown as `{set, last4}`, never as its value.",
        examples=[INTEGRATION_EXAMPLE["settings"]],
    )
    created_at: datetime = Field(description="When it was created.", examples=["2026-01-02T03:04:05+00:00"])
    updated_at: datetime = Field(
        description="When its settings or name last changed, or a sync last finished.",
        examples=["2026-01-02T03:04:05+00:00"],
    )
    last_sync_at: datetime | None = Field(
        description="When a sync last succeeded. Stored records are as fresh as this. Null before the first sync.",
        examples=["2026-01-02T04:00:00+00:00"],
    )
    last_error: str | None = Field(
        description="Why the status is `error`. Null when there is no error.",
        examples=["The provider rejected the token."],
    )
    last_error_hint: str | None = Field(
        description="What to do about `last_error`. Null when there is no error, or no advice for it.",
        examples=["Create a new token and save it."],
    )
    last_test: ConnectionTestResult | None = Field(
        description="The result of the last connection test. Null when it was never tested."
    )


class IntegrationSavedOut(IntegrationOut):
    test: ConnectionTestResult | None = Field(
        None,
        description="The result of the connection test this call ran. Left out when none ran: for a draft, for a"
        " change without `settings`, and while the account is not connected.",
    )


class SyncStartedOut(BaseModel):
    run_id: UUID = Field(
        description="The id of the queued sync run.", examples=["4a5b6c7d-8e9f-4a0b-9c1d-2e3f4a5b6c7d"]
    )


class SyncRunOut(BaseModel):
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
        examples=["succeeded"],
        json_schema_extra={"enum": [RUN_QUEUED, RUN_RUNNING, RUN_SUCCEEDED, RUN_FAILED]},
    )
    attempt: int = Field(
        description="1 for the first try. A failed run is tried again as a new run with a higher number.", examples=[1]
    )
    started_at: datetime | None = Field(
        description="When it started. Null while it waits.", examples=["2026-01-02T03:59:00+00:00"]
    )
    ended_at: datetime | None = Field(
        description="When it finished. Null before that.", examples=["2026-01-02T04:00:00+00:00"]
    )
    records_added: int = Field(description="How many records it added.", examples=[12])
    records_updated: int = Field(description="How many records it changed.", examples=[3])
    records_deleted: int = Field(description="How many records it marked as deleted.", examples=[0])
    error: str | None = Field(
        description="Why it failed. Null when it did not fail.", examples=["The provider did not answer."]
    )
    created_at: datetime = Field(description="When it was queued.", examples=["2026-01-02T03:58:59+00:00"])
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


class DeletingOut(BaseModel):
    status: Literal["deleting"] = Field(description="The new status of the integration.", examples=["deleting"])


class ConnectOut(BaseModel):
    authorization_url: str | None = Field(
        description="Open this in a browser, so that a person can allow access. It works once, for 10 minutes. Null"
        " when the connector needs no such step.",
        examples=["https://provider.example/authorize?response_type=code&client_id=made-up&state=made-up"],
    )
    redirect_url: str | None = Field(
        description="The address that must be registered at the provider. Null when the connector needs none.",
        examples=["https://connectors.example/api/oauth/callback"],
    )


NOT_FOUND = "No integration has this id."
DELETING = "The integration is being deleted."
CHANGED_MEANWHILE = "The status of the integration changed while the call ran."


@router.get(
    "",
    dependencies=[Depends(require_permission("read"))],
    **endpoint_docs(
        summary="List integrations",
        what="Returns the integrations the caller reaches, newest first. Secrets are never returned.",
        when="Use it to find the `id` of an integration, and to see which ones are `active`.",
        side_effects="None. It only reads.",
        response=PageOf[IntegrationOut],
        response_example={"items": [INTEGRATION_EXAMPLE], "next_cursor": None},
    ),
)
def list_integrations(
    request: Request,
    page: PageParams,
    connector: Annotated[
        str | None, Query(description="Return only integrations of the connector with this slug.", examples=["mailbox"])
    ] = None,
    status: Annotated[
        str | None,
        Query(
            description="Return only integrations with this status.",
            examples=["active"],
            json_schema_extra={"enum": list(STATUSES)},
        ),
    ] = None,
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
    **endpoint_docs(
        summary="Create an integration",
        what="Saves the settings of a new integration, tests the connection and returns the integration. Look at"
        " `status` and `test`: a failed test is still a 200, with the status `error`. An OAuth connector is not"
        " tested yet and gets the status `connecting`: then call `POST /api/integrations/{integration_id}/connect`.",
        when="Use it to connect one more account. To correct an integration, change it instead.",
        side_effects="Stores the settings, secrets encrypted, and calls the provider to test them. Scheduled syncs"
        " start when the status is `active` or `error`.",
        errors={
            "connector_not_found": "No enabled connector has this slug.",
            "validation_failed": "Also when `settings` do not fit the form of the connector.",
            "invalid_request": "The name is blank or too long.",
            "scope_missing": "A key that is limited to integration ids cannot create one, and a key for one"
            " connector only for that connector.",
            "integration_not_found": "The integration was deleted while the call ran.",
            "conflict": CHANGED_MEANWHILE,
        },
        response=IntegrationSavedOut,
        request_example={"connector_slug": "mailbox", "name": "Support mailbox", "settings": SETTINGS_EXAMPLE},
        response_example={**INTEGRATION_EXAMPLE, "last_sync_at": None, "test": {"ok": True}},
    ),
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
    progress = _run_progress(run)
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
        "progress_done": progress[0],
        "progress_total": progress[1],
    }


def _run_progress(run: SyncRun) -> tuple[int | None, int | None]:
    if not run.resource:
        return None, None
    from app.jobs.connector_jobs import get_position

    position = get_position(run.integration_id, run.resource)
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


@router.get(
    "/{integration_id}",
    dependencies=[Depends(require_integration("read"))],
    **endpoint_docs(
        summary="Read one integration",
        what="Returns one integration with its status, settings, last sync and last test. Secrets are never returned.",
        when="Use it to see whether an integration can be used, and why not: read `status`, `last_error` and"
        " `last_test`.",
        side_effects="None. It only reads.",
        errors={"integration_not_found": NOT_FOUND},
        response=IntegrationOut,
        response_example=INTEGRATION_EXAMPLE,
    ),
)
def read_integration(integration_id: IntegrationId) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    return serialize_integration(get_integration(integration_id))


SYNC_RUN_EXAMPLE = {
    "id": "4a5b6c7d-8e9f-4a0b-9c1d-2e3f4a5b6c7d",
    "job_type": "mailbox.sync_messages",
    "resource": "message",
    "mode": "incremental",
    "status": "succeeded",
    "attempt": 1,
    "started_at": "2026-01-02T03:59:00+00:00",
    "ended_at": "2026-01-02T04:00:00+00:00",
    "records_added": 12,
    "records_updated": 3,
    "records_deleted": 0,
    "error": None,
    "created_at": "2026-01-02T03:58:59+00:00",
    "progress_done": 12,
    "progress_total": 50,
}


@router.get(
    "/{integration_id}/sync-runs",
    dependencies=[Depends(require_integration("read"))],
    **endpoint_docs(
        summary="List sync runs",
        what="Returns the sync runs of one integration, newest first, with their result and how many records changed.",
        when="Use it to follow a sync you started, or to find out why stored records are old.",
        side_effects="None. It only reads.",
        errors={"integration_not_found": NOT_FOUND},
        response=PageOf[SyncRunOut],
        response_example={"items": [SYNC_RUN_EXAMPLE], "next_cursor": None},
    ),
)
def list_sync_runs(integration_id: IntegrationId, page: PageParams) -> ListPage:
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
    **endpoint_docs(
        summary="Change an integration",
        what="Changes the name, the settings, or both. New settings are tested, and `test` has the result. A failed"
        " test is still a 200, with the status `error`.",
        when="Use it to correct settings after an error, to replace a secret, to rename, or to finish a draft.",
        side_effects="Stores the change. With `settings`, calls the provider to test them and may change the status.",
        errors={
            "integration_not_found": NOT_FOUND,
            "integration_deleting": DELETING,
            "connector_not_found": "The connector is not enabled any more.",
            "validation_failed": "Also when `settings` do not fit the form of the connector.",
            "invalid_request": "The name is blank or too long, or `connector_slug` names another connector.",
            "conflict": f"`draft` is true, but the integration is not a draft. {CHANGED_MEANWHILE}",
        },
        response=IntegrationSavedOut,
        request_example={"name": "Sales mailbox", "settings": {"region": "eu"}},
        response_example={
            **INTEGRATION_EXAMPLE,
            "name": "Sales mailbox",
            "settings": {**INTEGRATION_EXAMPLE["settings"], "region": "eu"},
            "test": {"ok": True},
        },
    ),
)
def change_integration(integration_id: IntegrationId, body: IntegrationPatchRequest) -> dict[str, Any]:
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
    **endpoint_docs(
        summary="Test the connection",
        what="Tries the saved settings at the provider and returns the result. A failed test is a 200 with `ok` false"
        " and the `problems` to correct.",
        when="Use it when calls to the provider fail, or after something was corrected at the provider.",
        side_effects="Calls the provider. A passed test moves `error` to `active`, a failed one moves `active` to"
        " `error`.",
        errors={
            "integration_not_found": NOT_FOUND,
            "integration_deleting": DELETING,
            "integration_not_ready": "The integration is a draft, or its account is not connected yet.",
            "conflict": CHANGED_MEANWHILE,
        },
        response=ConnectionTestResult,
        response_example={
            "ok": False,
            "problems": [
                {
                    "field": "api_token",
                    "message": "The provider rejected the token.",
                    "hint": "Create a new token and save it.",
                }
            ],
        },
    ),
)
def test_integration(integration_id: IntegrationId) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    return test_saved_integration(integration_id)


@router.post(
    "/{integration_id}/sync",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Start a sync",
        what="Queues a sync of one resource and answers at once. The sync runs in the background.",
        when="Use it when you cannot wait for the next scheduled sync. Then follow the run with"
        " `GET /api/integrations/{integration_id}/sync-runs`.",
        side_effects="Calls the provider in the background and changes the stored records. A `full` sync also marks"
        " records that no longer exist at the provider as deleted.",
        errors={
            "integration_not_found": NOT_FOUND,
            "integration_deleting": DELETING,
            "integration_not_ready": "The integration is a draft, or its account is not connected yet.",
            "integration_paused": "The integration is paused.",
            "integration_disconnected": "The account must be connected again.",
            "connector_not_found": "The connector is not enabled any more.",
            "invalid_request": "`mode` is unknown, or the connector cannot sync this resource in this mode.",
            "conflict": "The same sync is queued or running already.",
        },
        response=SyncStartedOut,
        response_description="The sync is queued.",
        status_code=202,
    ),
)
def sync_integration(integration_id: IntegrationId, body: IntegrationSyncRequest) -> JSONResponse:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    run = start_sync(integration_id, body.resource, body.mode)
    return JSONResponse({"run_id": str(run.id)}, status_code=202)


@router.post(
    "/{integration_id}/pause",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Pause an integration",
        what="Stops an integration until it is resumed, and returns it with the status `paused`.",
        when="Use it to stop all use of an account for a while without losing its settings and records.",
        side_effects="Calls to its connector paths are refused with `integration_paused`, and no sync starts.",
        errors={
            "integration_not_found": NOT_FOUND,
            "integration_deleting": DELETING,
            "conflict": "The status is not `active` or `error`.",
        },
        response=IntegrationOut,
        response_example={**INTEGRATION_EXAMPLE, "status": "paused"},
    ),
)
def pause(integration_id: IntegrationId) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    return serialize_integration(pause_integration(integration_id))


@router.post(
    "/{integration_id}/resume",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Resume an integration",
        what="Makes a paused integration `active` again and returns it. The connection is not tested.",
        when="Use it to end a pause.",
        side_effects="Calls to its connector paths are accepted again, and scheduled syncs start again.",
        errors={
            "integration_not_found": NOT_FOUND,
            "integration_deleting": DELETING,
            "conflict": "The status is not `paused`.",
        },
        response=IntegrationOut,
        response_example=INTEGRATION_EXAMPLE,
    ),
)
def resume(integration_id: IntegrationId) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    return serialize_integration(resume_integration(integration_id))


@router.delete(
    "/{integration_id}",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Delete an integration",
        what="Marks the integration `deleting` and answers at once. A background job then removes it. After that, its"
        " id is answered with `integration_not_found`.",
        when="Use it when an account must not be used any more. To stop it for a while, pause it.",
        side_effects="Cannot be undone. Stops its jobs, ends the access at the provider, and deletes its records,"
        " settings and secrets. Nothing is deleted at the provider.",
        errors={"integration_not_found": NOT_FOUND, "conflict": CHANGED_MEANWHILE},
        response=DeletingOut,
        response_description="The delete is queued.",
        status_code=202,
    ),
)
def delete_integration(integration_id: IntegrationId) -> JSONResponse:
    set_integration_id(str(integration_id))
    return JSONResponse(request_delete(integration_id), status_code=202)


@router.post(
    "/{integration_id}/connect",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Start an account connection",
        what="Returns the address where a person allows access to the account at the provider. For a connector that"
        " needs no such step, both fields are null.",
        when="Use it when the status is `connecting` or `disconnected`. Give the `authorization_url` to a person:"
        " a program cannot finish this step. Then read the integration until it is `active`.",
        side_effects="Creates a link that works once, for 10 minutes. A `disconnected` or `error` integration moves"
        " to `connecting`. The provider is not called yet.",
        errors={
            "integration_not_found": NOT_FOUND,
            "integration_deleting": DELETING,
            "integration_not_ready": "The integration is a draft.",
            "integration_paused": "The integration is paused.",
            "connector_not_found": "The connector is not enabled any more.",
            "invalid_request": "The settings have no OAuth client id.",
            "conflict": CHANGED_MEANWHILE,
        },
        response=ConnectOut,
    ),
)
def connect_integration(integration_id: IntegrationId, request: Request) -> dict[str, str | None]:
    from app.auth.scopes import current_user_id
    from app.oauth import start_connect

    set_integration_id(str(integration_id))
    refuse_if_deleting(get_integration(integration_id))
    return start_connect(integration_id, current_user_id(request))
