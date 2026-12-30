"""Google Calendar connector: form, Google OAuth, and read-only calendars and events."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.kit import ConnectorJob, OAuthConfig

from .client import READ_SCOPE
from .connection_test import requested_scopes, test_connection
from .form import GoogleCalendarForm
from .resources import EVENT, RESOURCE_TYPES, SLUG
from .routes import router as read_router
from .sync import run_backfill, run_sync
from .workflows import workflows as workflows

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
CALENDAR_API_BASE = "https://www.googleapis.com"

# How often changes are fetched. A sync with no changes is one call, plus one for each calendar.
SYNC_EVERY = "5m"

router = APIRouter()
router.include_router(read_router)


def oauth_scopes(settings: dict[str, Any]) -> tuple[str, ...]:
    return requested_scopes(settings)


def point_at(base_url: str) -> None:
    """Aim this connector at a running fake Google server."""

    global AUTHORIZE_URL, TOKEN_URL, REVOKE_URL, TOKENINFO_URL, CALENDAR_API_BASE, oauth
    AUTHORIZE_URL = f"{base_url}/authorize"
    TOKEN_URL = f"{base_url}/token"
    REVOKE_URL = f"{base_url}/revoke"
    TOKENINFO_URL = f"{base_url}/tokeninfo"
    CALENDAR_API_BASE = base_url
    oauth = _oauth_config()


def _oauth_config() -> OAuthConfig:
    return OAuthConfig(
        authorize_url=AUTHORIZE_URL,
        token_url=TOKEN_URL,
        revoke_url=REVOKE_URL,
        scopes=(READ_SCOPE,),
        extra_params={"access_type": "offline", "prompt": "consent"},
        pkce=True,
    )


slug = SLUG
name = "Google Calendar"
description = "Connect a Google account and read its calendars, events, and free time."
icon = "google-calendar"
form = GoogleCalendarForm
resource_types = RESOURCE_TYPES
jobs = [
    ConnectorJob(
        type="google-calendar.backfill",
        handler=run_backfill,
        kind="backfill",
        resource=EVENT,
        trigger="connect",
    ),
    ConnectorJob(
        type="google-calendar.sync",
        handler=run_sync,
        kind="incremental",
        resource=EVENT,
        schedule=SYNC_EVERY,
        trigger="sync",
    ),
]
connection_test = test_connection
oauth = _oauth_config()
