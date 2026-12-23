"""OAuth helpers. Token flows land in a later ticket."""

from __future__ import annotations

from typing import Any


def authorization_url(connector: str, **kwargs: Any) -> str:
    raise NotImplementedError("kit.oauth.authorization_url is filled by a later ticket")


def exchange_code(connector: str, code: str, **kwargs: Any) -> dict[str, Any]:
    raise NotImplementedError("kit.oauth.exchange_code is filled by a later ticket")


def refresh_token(connector: str, refresh_token: str, **kwargs: Any) -> dict[str, Any]:
    raise NotImplementedError("kit.oauth.refresh_token is filled by a later ticket")
