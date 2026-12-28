from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select

from app.auth.scopes import check_all_integrations, check_permission
from app.call_log.models import ApiCall
from app.db import get_session_factory

DEFAULT_LIMIT = 100
MAX_LIMIT = 500


def _check_scope(request: Request) -> None:
    # The log covers every key and integration.
    check_permission(request, "read")
    check_all_integrations(request)


router = APIRouter(prefix="/call-log", dependencies=[Depends(_check_scope)])


def serialize_call(call: ApiCall) -> dict[str, Any]:
    return {
        "id": str(call.id),
        "time": call.time.isoformat(),
        "key_id": str(call.key_id) if call.key_id else None,
        "integration_id": str(call.integration_id) if call.integration_id else None,
        "method": call.method,
        "path": call.path,
        "status": call.status,
        "duration_ms": call.duration_ms,
        "request_id": call.request_id,
    }


@router.get("")
def list_calls(
    key_id: UUID | None = None,
    integration_id: UUID | None = None,
    status: Annotated[int | None, Query(ge=100, le=599)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> dict[str, list[dict[str, Any]]]:
    """Return the newest matching calls first."""

    query = select(ApiCall).order_by(ApiCall.time.desc(), ApiCall.id.desc()).limit(limit)
    if key_id is not None:
        query = query.where(ApiCall.key_id == key_id)
    if integration_id is not None:
        query = query.where(ApiCall.integration_id == integration_id)
    if status is not None:
        query = query.where(ApiCall.status == status)
    with get_session_factory()() as session:
        return {"calls": [serialize_call(call) for call in session.scalars(query)]}
