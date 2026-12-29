"""The checklist that guides a new install: four steps, each worked out from what is really there."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import CheckConstraint, DateTime, Integer, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.api_keys.models import ApiKey
from app.auth.scopes import require_all_integrations
from app.call_log.models import ApiCall
from app.connectors.registry import get_enabled
from app.db import Base, get_session_factory
from app.endpoint_docs import endpoint_docs
from app.idempotency import require_idempotency
from app.integrations.models import Integration, IntegrationStatusHistory
from app.security_headers import LOCAL_HOSTS
from app.settings import load_settings

ROW_ID = 1

router = APIRouter(prefix="/first-run", tags=["System"])


class FirstRun(Base):
    """What cannot be worked out later. One row, because one install serves one team."""

    __tablename__ = "first_run"
    __table_args__ = (CheckConstraint(f"id = {ROW_ID}", name="ck_first_run_one_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    first_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StepOut(BaseModel):
    name: Literal["public_url", "integration", "api_key", "first_call"] = Field(
        description="`public_url`: `PUBLIC_URL` is not an address of this machine only. `integration`: an"
        " integration was connected. `api_key`: an API key was made. `first_call`: a call with an API key"
        " succeeded.",
        examples=["public_url"],
    )
    done: bool = Field(description="True when the step is done.", examples=[True])


class CallableIntegrationOut(BaseModel):
    id: UUID = Field(description="The id of the integration.", examples=["7c9e6679-7425-40de-944b-e07fc1f90ae7"])
    connector_slug: str = Field(description="The slug of its connector.", examples=["mailbox"])


class FirstRunOut(BaseModel):
    steps: list[StepOut] = Field(description="The four steps, in the order to show them.")
    done: bool = Field(description="True when every step is done.", examples=[False])
    dismissed: bool = Field(description="True when an admin dismissed the checklist.", examples=[False])
    public_url: str = Field(description="`PUBLIC_URL` of this install.", examples=["https://connectors.example.com"])
    integration: CallableIntegrationOut | None = Field(
        description="The oldest `active` integration, to make the first call to. Null when there is none."
    )


def _save_once(db: Session, column: str, value: Any) -> None:
    """Store a time, unless one is stored already."""

    statement = insert(FirstRun).values(id=ROW_ID, **{column: value})
    kept = func.coalesce(getattr(FirstRun, column), statement.excluded[column])
    db.execute(statement.on_conflict_do_update(index_elements=[FirstRun.id], set_={column: kept}))


def _public_url_set(public_url: str) -> bool:
    return (urlparse(public_url).hostname or "") not in LOCAL_HOSTS


def _integration_connected(db: Session) -> bool:
    # The history keeps the step done when the integration is paused or fails later.
    was_active = exists().where(IntegrationStatusHistory.new_status == "active")
    is_active = exists().where(Integration.status == "active")
    return bool(db.scalar(select(was_active | is_active)))


def _first_call_made(db: Session, saved: FirstRun | None) -> bool:
    if saved is not None and saved.first_call_at is not None:
        return True
    called_at = db.scalar(
        select(ApiCall.time)
        .where(ApiCall.key_id.is_not(None), ApiCall.status.between(200, 299))
        .order_by(ApiCall.time)
        .limit(1)
    )
    if called_at is None:
        return False
    _save_once(db, "first_call_at", called_at)  # the call log is cleared later
    return True


def _callable_integration(db: Session) -> dict[str, str] | None:
    active = select(Integration).where(Integration.status == "active").order_by(Integration.created_at, Integration.id)
    for integration in db.scalars(active):
        if get_enabled(integration.connector_slug) is not None:
            return {"id": str(integration.id), "connector_slug": integration.connector_slug}
    return None


def read_first_run(db: Session) -> dict[str, Any]:
    saved = db.get(FirstRun, ROW_ID)
    public_url = load_settings().PUBLIC_URL
    steps = {
        "public_url": _public_url_set(public_url),
        "integration": _integration_connected(db),
        "api_key": bool(db.scalar(select(exists().where(ApiKey.id.is_not(None))))),
        "first_call": _first_call_made(db, saved),
    }
    return {
        "steps": [{"name": name, "done": done} for name, done in steps.items()],
        "done": all(steps.values()),
        "dismissed": saved is not None and saved.dismissed_at is not None,
        "public_url": public_url,
        "integration": _callable_integration(db),
    }


@router.get(
    "",
    dependencies=[Depends(require_all_integrations("read"))],
    **endpoint_docs(
        summary="Read the first-run checklist",
        what="Returns the four steps of a new install and which of them are done. Each one is worked out from what"
        " is really there. No call can tick a step.",
        when="Use it to see what is still missing before a new install is useful.",
        side_effects="The first time it finds a successful call made with an API key, it saves the time of that"
        " call, because the call log is cleared.",
        response=FirstRunOut,
    ),
)
def get_first_run() -> dict[str, Any]:
    with get_session_factory().begin() as db:
        return read_first_run(db)


@router.post(
    "/dismiss",
    dependencies=[Depends(require_all_integrations("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Dismiss the first-run checklist",
        what="Hides the checklist on the dashboard and returns it. A checklist that is dismissed already stays so.",
        when="Use it when the team does not need the checklist.",
        side_effects="The checklist is hidden for every admin of this install. It cannot be undone.",
        response=FirstRunOut,
    ),
)
def dismiss_first_run() -> dict[str, Any]:
    with get_session_factory().begin() as db:
        _save_once(db, "dismissed_at", func.now())
        return read_first_run(db)
