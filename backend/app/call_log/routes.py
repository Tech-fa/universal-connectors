from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth.scopes import require_all_integrations
from app.call_log.models import ApiCall
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.pagination import ListPage, PageOf, PageParams, paginate

# The log covers every key and integration.
router = APIRouter(
    prefix="/call-log", dependencies=[Depends(require_all_integrations("read"))], tags=["Call log"]
)

KEY_ID_EXAMPLE = "9b2f1c34-5a6d-4e7f-8a9b-0c1d2e3f4a5b"
INTEGRATION_ID_EXAMPLE = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


class CallOut(BaseModel):
    id: UUID = Field(description="The id of this log row.", examples=["c0a80101-1234-4f6a-9b8c-7d6e5f4a3b2c"])
    time: datetime = Field(description="When the call arrived.", examples=["2026-01-02T03:04:05+00:00"])
    key_id: UUID | None = Field(
        description="The API key that made the call. Null for a web session or an unknown key.",
        examples=[KEY_ID_EXAMPLE],
    )
    integration_id: UUID | None = Field(
        description="The integration the call was about. Null when it was about none.",
        examples=[INTEGRATION_ID_EXAMPLE],
    )
    method: str = Field(description="The HTTP method.", examples=["GET"])
    path: str = Field(description="The path, without the query string.", examples=["/api/integrations"])
    status: int = Field(description="The HTTP status of the answer.", examples=[200])
    duration_ms: int = Field(description="How long the call took, in milliseconds.", examples=[12])
    request_id: str = Field(
        description="The `X-Request-Id` of the call. An error body has the same id.",
        examples=["0b0f5c1e-6b8e-4a53-9d43-3f1f6a2b7c8d"],
    )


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


@router.get(
    "",
    **endpoint_docs(
        summary="List past API calls",
        what="Returns the calls made to this API, newest first. Bodies, headers and query strings are not stored.",
        when="Use it to find out what happened to a call, or to see what a key or an integration was used for."
        " Filters can be combined.",
        side_effects="None. It only reads. This call is logged too.",
        response=PageOf[CallOut],
    ),
)
def list_calls(
    page: PageParams,
    key_id: Annotated[
        UUID | None, Query(description="Return only calls made with this API key.", examples=[KEY_ID_EXAMPLE])
    ] = None,
    integration_id: Annotated[
        UUID | None,
        Query(description="Return only calls about this integration.", examples=[INTEGRATION_ID_EXAMPLE]),
    ] = None,
    status: Annotated[
        int | None,
        Query(ge=100, le=599, description="Return only calls answered with this HTTP status.", examples=[404]),
    ] = None,
) -> ListPage:
    """Return the newest matching calls first."""

    query = select(ApiCall)
    if key_id is not None:
        query = query.where(ApiCall.key_id == key_id)
    if integration_id is not None:
        query = query.where(ApiCall.integration_id == integration_id)
    if status is not None:
        query = query.where(ApiCall.status == status)
    with get_session_factory()() as session:
        return paginate(
            session, query, page, sort=ApiCall.time, row_id=ApiCall.id, serialize=serialize_call
        )
