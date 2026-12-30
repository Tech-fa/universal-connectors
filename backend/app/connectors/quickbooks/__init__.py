"""QuickBooks Online connector: form, Intuit sign-in, and read-only accounting records."""

from __future__ import annotations

from fastapi import APIRouter

from app.kit import ConnectorJob, OAuthConfig

from .connection_test import test_connection
from .disconnect import on_delete as on_delete
from .errors import SCOPE
from .form import QuickBooksForm
from .resources import INVOICE, RESOURCE_TYPES, SLUG
from .routes import router as read_router
from .sync import run_backfill, run_sync
from .workflows import workflows as workflows

AUTHORIZE_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
REVOKE_URL = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
API_BASES = {
    "production": "https://quickbooks.api.intuit.com",
    "sandbox": "https://sandbox-quickbooks.api.intuit.com",
}

# A sync without changes is one call, so this is about 3,000 of the 500,000 free calls a month.
SYNC_EVERY = "15m"

router = APIRouter()
router.include_router(read_router)


def point_at(base_url: str) -> None:
    """Aim this connector at a running fake Intuit server."""

    global AUTHORIZE_URL, TOKEN_URL, REVOKE_URL, API_BASES, oauth
    AUTHORIZE_URL = f"{base_url}/connect/oauth2"
    TOKEN_URL = f"{base_url}/oauth2/v1/tokens/bearer"
    REVOKE_URL = f"{base_url}/v2/oauth2/tokens/revoke"
    API_BASES = {name: f"{base_url}/{name}" for name in ("production", "sandbox")}
    oauth = _oauth_config()


def _oauth_config() -> OAuthConfig:
    # Intuit does not document PKCE. No revoke address: see disconnect.py.
    return OAuthConfig(authorize_url=AUTHORIZE_URL, token_url=TOKEN_URL, scopes=(SCOPE,), pkce=False)


slug = SLUG
name = "QuickBooks Online"
description = "Read invoices, payments, bills, customers, vendors, items, and accounts from a QuickBooks company."
icon = "quickbooks"
form = QuickBooksForm
resource_types = RESOURCE_TYPES
jobs = [
    ConnectorJob(
        type="quickbooks.backfill",
        handler=run_backfill,
        kind="backfill",
        resource=INVOICE,
        trigger="connect",
    ),
    ConnectorJob(
        type="quickbooks.sync",
        handler=run_sync,
        kind="incremental",
        resource=INVOICE,
        schedule=SYNC_EVERY,
        trigger="sync",
    ),
]
connection_test = test_connection
oauth = _oauth_config()
