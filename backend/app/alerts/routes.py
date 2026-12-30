from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.alerts.incidents import URL_SECRET, save_result
from app.alerts.messages import TEST_MESSAGE, message_body
from app.alerts.models import ROW_ID, AlertIncident, AlertSettings
from app.auth.scopes import require_all_integrations
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.errors import ApiError
from app.idempotency import require_idempotency
from app.outbound import MAX_URL_LENGTH, AddressError, DeliveryError, check_url, host_of, parse_url, post_json
from app.vault import VaultError, delete_install_secret, read_install_secret, store_install_secret

router = APIRouter(prefix="/alerts", tags=["System"])

UNREADABLE = "The saved address cannot be decrypted."
UNREADABLE_HINT = "Save the address again, or put the missing key back in MASTER_KEYS."


class AlertsIn(BaseModel):
    webhook_url: str = Field(
        min_length=1,
        max_length=MAX_URL_LENGTH,
        description="The https address that receives the alerts, such as an incoming webhook of a chat tool. It is"
        " stored encrypted and never returned.",
        examples=["https://hooks.example.com/services/made-up"],
    )


class AlertsOut(BaseModel):
    enabled: bool = Field(description="True when an address is saved.", examples=[True])
    webhook_host: str | None = Field(
        description="The host of the saved address. The rest may be a secret, so it is not returned. Null when"
        " alerts are off, or when the address cannot be decrypted.",
        examples=["hooks.example.com"],
    )
    last_sent_at: datetime | None = Field(
        description="When the receiver last accepted a message, a test included. Null when it never did.",
        examples=["2026-01-15T09:30:00Z"],
    )
    last_error: str | None = Field(
        description="Why the latest message was not accepted. Null when it was.",
        examples=["The receiver answered with status 404."],
    )
    last_error_at: datetime | None = Field(
        description="When that happened. Null when the latest message was accepted.",
        examples=["2026-01-15T09:30:00Z"],
    )


class AlertTestOut(BaseModel):
    ok: bool = Field(description="True when the receiver accepted the test.", examples=[False])
    message: str = Field(description="What happened.", examples=["The receiver answered with status 404."])
    hint: str | None = Field(
        description="What to do when `ok` is false, otherwise null.",
        examples=["Check that the address is right and that the receiver still accepts it."],
    )


def _read(session: Session) -> dict[str, Any]:
    saved = session.get(AlertSettings, ROW_ID)
    host = None
    if saved is not None:
        try:
            host = host_of(parse_url(str(read_install_secret(session, URL_SECRET))))
        except (AddressError, VaultError):
            host = None
    return {
        "enabled": saved is not None,
        "webhook_host": host,
        "last_sent_at": None if saved is None else saved.last_sent_at,
        "last_error": None if saved is None else saved.last_error,
        "last_error_at": None if saved is None else saved.last_error_at,
    }


@router.get(
    "",
    dependencies=[Depends(require_all_integrations("read"))],
    **endpoint_docs(
        summary="Read the alert settings",
        what="Says whether alerts are on, which host receives them, and how the latest message went.",
        when="Use it to check that someone is told when an integration stops working.",
        side_effects="None. It only reads.",
        response=AlertsOut,
    ),
)
def get_alerts() -> dict[str, Any]:
    with get_session_factory()() as session:
        return _read(session)


@router.put(
    "",
    dependencies=[Depends(require_all_integrations("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Turn on alerts",
        what="Saves the address that receives alerts, or replaces it. From then on, one message is sent when an"
        " integration has been `error` or `disconnected` for 5 minutes, and one when it works again.",
        when="Use it once per install, and again when the address changes. Then send a test.",
        side_effects="Stores the address encrypted. Nothing is sent. Integrations that stopped working before"
        " alerts were turned on are not reported.",
        errors={
            "invalid_request": "The address is not a valid https URL, its host was not found, or it leads to a"
            " private network."
        },
        response=AlertsOut,
    ),
)
def put_alerts(body: AlertsIn) -> dict[str, Any]:
    url = body.webhook_url.strip()
    try:
        check_url(url)
    except AddressError as exc:
        raise ApiError("invalid_request", str(exc), hint=exc.hint) from None
    cleared = {"last_sent_at": None, "last_error": None, "last_error_at": None}
    with get_session_factory().begin() as session:
        session.execute(
            insert(AlertSettings)
            .values(id=ROW_ID, **cleared)
            .on_conflict_do_update(index_elements=[AlertSettings.id], set_=cleared)
        )
        store_install_secret(session, URL_SECRET, url)
        return _read(session)


@router.delete(
    "",
    dependencies=[Depends(require_all_integrations("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Turn off alerts",
        what="Deletes the saved address. It is a success when alerts are off already.",
        when="Use it when nobody should be told any more.",
        side_effects="Alerts and recovery messages that were not sent yet are dropped.",
        response=AlertsOut,
    ),
)
def delete_alerts() -> dict[str, Any]:
    with get_session_factory().begin() as session:
        # In the order in which a delivery locks them.
        session.execute(delete(AlertIncident))
        session.execute(delete(AlertSettings))
        delete_install_secret(session, URL_SECRET)
        return _read(session)


@router.post(
    "/test",
    dependencies=[Depends(require_all_integrations("manage")), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Send a test alert",
        what="Sends a test message to the saved address now, once, and returns how it went. A message that was not"
        " accepted is a 200 with `ok` false.",
        when="Use it after saving an address, or to find out why alerts do not arrive.",
        side_effects="Posts a message to the receiver.",
        errors={"conflict": "Alerts are off."},
        response=AlertTestOut,
        response_example={"ok": True, "message": "The receiver accepted the test alert.", "hint": None},
    ),
)
def test_alerts() -> dict[str, Any]:
    with get_session_factory()() as session:
        if session.get(AlertSettings, ROW_ID) is None:
            raise ApiError("conflict", "Alerts are off.", hint="Save an address first.")
        try:
            url = str(read_install_secret(session, URL_SECRET))
        except VaultError:
            return {"ok": False, "message": UNREADABLE, "hint": UNREADABLE_HINT}
    # No database connection is held while the receiver is called.
    error: AddressError | DeliveryError | None = None
    try:
        post_json(url, message_body(url, TEST_MESSAGE))
    except (AddressError, DeliveryError) as exc:
        error = exc
    with get_session_factory().begin() as session:
        save_result(session, None if error is None else str(error))
    if error is not None:
        return {"ok": False, "message": str(error), "hint": error.hint}
    return {"ok": True, "message": "The receiver accepted the test alert.", "hint": None}
