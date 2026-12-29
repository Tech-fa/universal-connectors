"""Gmail connector: form, Google OAuth, and the connected address."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.kit import ConnectorJob, OAuthConfig, endpoint_docs, vault
from app.kit.vault import VaultError

from .backfill import run_backfill
from .connection_test import requested_scopes, test_connection
from .form import GmailForm
from .resources import MESSAGE, RESOURCE_TYPES
from .routes_read import router as read_router
from .routes_write import router as write_router
from .sync import run_sync
from .watch import on_delete as on_delete
from .watch import on_pause as on_pause
from .watch import on_resume as on_resume
from .watch import start as start
from .watch import stop as stop
from .workflows import workflows as workflows

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
GMAIL_API_BASE = "https://gmail.googleapis.com"
PUBSUB_API_BASE = "https://pubsub.googleapis.com"

router = APIRouter()


class AccountOut(BaseModel):
    email: str = Field(description="The connected Gmail address.", examples=["ada@example.com"])


@router.get(
    "/account",
    **endpoint_docs(
        summary="Read the connected Gmail address",
        what="Returns the Gmail address stored when this integration was connected.",
        when="Use it to confirm which account this integration holds. The answer comes from this install, not from a live Gmail call.",
        side_effects="None. It only reads the stored address.",
        response=AccountOut,
        response_example={"email": "ada@example.com"},
    ),
)
def read_account() -> dict[str, str]:
    try:
        email = vault.get("connected_email")
    except VaultError:
        email = ""
    return {"email": email if isinstance(email, str) else ""}


router.include_router(read_router)
router.include_router(write_router)


def oauth_scopes(settings: dict[str, Any]) -> tuple[str, ...]:
    return requested_scopes(settings)


def point_at(base_url: str) -> None:
    """Aim this connector at a running fake Google server."""

    global AUTHORIZE_URL, TOKEN_URL, REVOKE_URL, TOKENINFO_URL, GMAIL_API_BASE, PUBSUB_API_BASE, oauth
    AUTHORIZE_URL = f"{base_url}/authorize"
    TOKEN_URL = f"{base_url}/token"
    REVOKE_URL = f"{base_url}/revoke"
    TOKENINFO_URL = f"{base_url}/tokeninfo"
    GMAIL_API_BASE = base_url
    PUBSUB_API_BASE = base_url
    oauth = _oauth_config()


def _oauth_config() -> OAuthConfig:
    return OAuthConfig(
        authorize_url=AUTHORIZE_URL,
        token_url=TOKEN_URL,
        revoke_url=REVOKE_URL,
        scopes=("gmail.readonly",),
        extra_params={"access_type": "offline", "prompt": "consent"},
        pkce=True,
    )


slug = "gmail"
name = "Gmail"
description = "Connect a Gmail account with Google sign-in."
icon = "gmail"
form = GmailForm
resource_types = RESOURCE_TYPES
jobs = [
    ConnectorJob(
        type="gmail.backfill",
        handler=run_backfill,
        kind="backfill",
        resource=MESSAGE,
        trigger="connect",
    ),
    ConnectorJob(
        type="gmail.sync",
        handler=run_sync,
        kind="incremental",
        resource=MESSAGE,
        trigger="sync",
    ),
]
connection_test = test_connection
oauth = _oauth_config()
