"""Fake OAuth connector used only by tests."""

from __future__ import annotations

import threading
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.kit import (
    ConnectorJob,
    OAuthConfig,
    ResourceType,
    endpoint_docs,
    get_connector_settings,
    ui_field,
    vault,
)
from app.kit import http as kit_http
from app.kit import oauth as kit_oauth

router = APIRouter()

AUTHORIZE_URL = "http://127.0.0.1:9/authorize"
TOKEN_URL = "http://127.0.0.1:9/token"
REVOKE_URL = "http://127.0.0.1:9/revoke"
STOP_URL = "http://127.0.0.1:9/stop"
delete_calls = 0
job_hold: threading.Event | None = None
job_entered: threading.Event | None = None


def reset_delete_fakes() -> None:
    global delete_calls, job_hold, job_entered
    delete_calls = 0
    job_hold = None
    job_entered = None


class PingOut(BaseModel):
    status: str = Field(description="Always `ok`.", examples=["ok"])
    token_set: str = Field(description="`true` when an access token is stored.", examples=["true"])
    client_id: str = Field(description="The OAuth client id of the integration.", examples=["made-up-client"])


class AccessTokenOut(BaseModel):
    access_token: str = Field(description="The current access token.", examples=["made-up-token"])


@router.get(
    "/ping",
    **endpoint_docs(
        summary="Ping the OAuth demo provider",
        what="Answers `ok` when the integration has an access token.",
        when="Use it to check that the account is connected.",
        side_effects="None.",
        response=PingOut,
    ),
)
def ping(settings: dict[str, Any] = Depends(get_connector_settings)) -> dict[str, str]:
    token = kit_oauth.access_token()
    return {"status": "ok", "token_set": "true" if token else "false", "client_id": str(settings.get("client_id", ""))}


@router.get(
    "/token",
    **endpoint_docs(
        summary="Read the access token",
        what="Returns the current access token of the integration.",
        when="Use it in tests of the token refresh.",
        side_effects="None.",
        response=AccessTokenOut,
    ),
)
def read_token() -> dict[str, str]:
    return {"access_token": kit_oauth.access_token()}


class OAuthDemoForm(BaseModel):
    client_id: str = ui_field(
        label="Client id",
        help="OAuth client id from the provider console.",
        field_type="text",
        required=True,
    )
    client_secret: str = ui_field(
        label="Client secret",
        help="OAuth client secret from the provider console.",
        field_type="secret",
        required=True,
        secret=True,
    )


def sync_oauthdemo(payload: dict[str, Any]) -> dict[str, Any]:
    if job_entered is not None:
        job_entered.set()
    if job_hold is not None:
        job_hold.wait(timeout=10)
    return payload


def on_delete() -> None:
    """End the provider subscription. Tests count this call."""

    global delete_calls
    delete_calls += 1
    kit_http.post(STOP_URL)


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    try:
        token = vault.get("oauth_access_token")
    except Exception:  # noqa: BLE001 - a missing token is a failed test
        token = None
    if not token:
        return {
            "ok": False,
            "problems": [
                {
                    "field": "client_id",
                    "message": "The account is not connected.",
                    "hint": "Connect the account, then run the test again.",
                }
            ],
        }
    if config.get("client_id") == "fail":
        return {
            "ok": False,
            "problems": [
                {
                    "field": "client_id",
                    "message": "The demo provider rejected client_id.",
                    "hint": "Set client_id to a value other than fail.",
                }
            ],
        }
    return {"ok": True}


slug = "oauthdemo"
name = "OAuth Demo"
description = "Fake OAuth connector used by tests."
icon = "oauthdemo"
form = OAuthDemoForm
resource_types = [
    ResourceType(
        name="item",
        schema={
            "type": "object",
            "required": ["id"],
            "properties": {"id": {"type": "string", "description": "The id of the item.", "examples": ["i-1"]}},
        },
    ),
]
jobs = [
    ConnectorJob(
        type="oauthdemo.sync",
        handler=sync_oauthdemo,
        kind="incremental",
        resource="item",
        trigger="sync",
    )
]
connection_test = test_connection
oauth = OAuthConfig(
    authorize_url=AUTHORIZE_URL,
    token_url=TOKEN_URL,
    revoke_url=REVOKE_URL,
    scopes=("demo.read",),
    extra_params={"access_type": "offline"},
    pkce=True,
)


def point_at(authorize_url: str, token_url: str, revoke_url: str, stop_url: str | None = None) -> None:
    """Aim this connector at a running fake provider and rebuild the declaration."""

    global AUTHORIZE_URL, TOKEN_URL, REVOKE_URL, STOP_URL, oauth
    AUTHORIZE_URL = authorize_url
    TOKEN_URL = token_url
    REVOKE_URL = revoke_url
    if stop_url is not None:
        STOP_URL = stop_url
    elif revoke_url.endswith("/revoke"):
        STOP_URL = revoke_url[: -len("/revoke")] + "/stop"
    oauth = OAuthConfig(
        authorize_url=authorize_url,
        token_url=token_url,
        revoke_url=revoke_url,
        scopes=("demo.read",),
        extra_params={"access_type": "offline"},
        pkce=True,
    )
