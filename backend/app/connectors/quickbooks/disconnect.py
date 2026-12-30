"""End the access at Intuit when the integration is deleted."""

from __future__ import annotations

import httpx

from app.kit import oauth, runtime
from app.kit.context import get_vault_integration
from app.kit.errors import ApiError

from .resources import SLUG

NO_ACCESS = frozenset({"integration_disconnected", "integration_not_ready"})


def on_delete() -> None:
    """Revoke the grant.

    Intuit wants the client ID and secret in the Authorization header here, which is not how the core
    revokes a token, so the connector does it and declares no revoke address.
    """

    integration_id = get_vault_integration()
    found = [item for item in runtime.list_integrations(SLUG) if item.id == integration_id]
    if not found:
        return
    settings = found[0].settings
    try:
        # A new token shows that there is still access to end.
        token = oauth.refresh()
    except ApiError as exc:
        if exc.code in NO_ACCESS:
            return
        raise
    from app.connectors.quickbooks import REVOKE_URL

    response = httpx.post(
        REVOKE_URL,
        json={"token": token},
        auth=(str(settings["client_id"]), str(settings["client_secret"])),
        headers={"Accept": "application/json"},
        timeout=30.0,
    )
    if response.status_code >= 400:
        raise RuntimeError("Intuit refused to revoke the token")
