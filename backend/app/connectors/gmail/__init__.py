"""Gmail connector: form, Google OAuth, and the connected address."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.kit import ConnectorJob, OAuthConfig, ResourceType, vault
from app.kit.vault import VaultError

from .connection import requested_scopes, test_connection
from .form import GmailForm

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
GMAIL_API_BASE = "https://gmail.googleapis.com"

router = APIRouter()


@router.get("/account")
def read_account() -> dict[str, str]:
    try:
        email = vault.get("connected_email")
    except VaultError:
        email = ""
    return {"email": email if isinstance(email, str) else ""}


def oauth_scopes(settings: dict[str, Any]) -> tuple[str, ...]:
    return requested_scopes(settings)


def sync_gmail(payload: dict[str, Any]) -> dict[str, Any]:
    return payload


def point_at(base_url: str) -> None:
    """Aim this connector at a running fake Google server."""

    global AUTHORIZE_URL, TOKEN_URL, REVOKE_URL, TOKENINFO_URL, GMAIL_API_BASE, oauth
    AUTHORIZE_URL = f"{base_url}/authorize"
    TOKEN_URL = f"{base_url}/token"
    REVOKE_URL = f"{base_url}/revoke"
    TOKENINFO_URL = f"{base_url}/tokeninfo"
    GMAIL_API_BASE = base_url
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
resource_types = [
    ResourceType(
        name="message",
        schema={
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string"},
                "threadId": {"type": "string"},
                "labelIds": {"type": "array", "items": {"type": "string"}},
                "snippet": {"type": "string"},
            },
        },
        searchable_fields=("snippet",),
    ),
]
jobs = [ConnectorJob(type="gmail.sync", handler=sync_gmail)]
connection_test = test_connection
oauth = _oauth_config()
