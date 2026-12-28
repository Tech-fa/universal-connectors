"""OAuth helpers a connector can call. The core owns connect, callback, and refresh."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.kit.context import get_vault_integration

__all__ = [
    "access_token",
    "authorization_url",
    "exchange_code",
    "redirect_url",
    "refresh",
    "refresh_token",
]


def authorization_url(connector: str, **kwargs: Any) -> str:
    from app.oauth import authorization_url as core_authorization_url

    return core_authorization_url(connector, **kwargs)


def exchange_code(connector: str, code: str, **kwargs: Any) -> dict[str, Any]:
    from app.oauth import exchange_code as core_exchange_code

    if "integration_id" not in kwargs:
        kwargs = {**kwargs, "integration_id": get_vault_integration()}
    return core_exchange_code(connector, code, **kwargs)


def refresh_token(connector: str, refresh_token: str, **kwargs: Any) -> dict[str, Any]:
    from app.oauth import refresh_token as core_refresh_token

    if "integration_id" not in kwargs:
        kwargs = {**kwargs, "integration_id": get_vault_integration()}
    return core_refresh_token(connector, refresh_token, **kwargs)


def access_token(*, force_refresh: bool = False) -> str:
    from app.oauth import access_token as core_access_token

    return core_access_token(get_vault_integration(), force_refresh=force_refresh)


def refresh() -> str:
    """Refresh after a provider 401 and return the new access token."""

    from app.oauth import access_token as core_access_token

    return core_access_token(get_vault_integration(), force_refresh=True)


def redirect_url() -> str:
    from app.oauth import redirect_url as core_redirect_url

    return core_redirect_url()


def integration_access_token(integration_id: UUID) -> str:
    from app.oauth import access_token as core_access_token

    return core_access_token(integration_id)
