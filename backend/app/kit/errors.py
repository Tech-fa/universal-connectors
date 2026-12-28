"""Errors connectors raise through the kit."""

from __future__ import annotations

from datetime import datetime

from app.errors import ApiError

__all__ = [
    "ApiError",
    "AuthError",
    "ConnectorError",
    "PermanentError",
    "RateLimitError",
    "RetryableError",
]


class ConnectorError(Exception):
    """Base error for connector failures."""


class AuthError(ConnectorError):
    """Raised when provider credentials are missing or rejected."""


class RetryableError(ConnectorError):
    """Raised when the connector should retry the operation."""


class RateLimitError(RetryableError):
    """Raised when the provider asks the integration to wait before calling again."""

    def __init__(
        self,
        message: str = "The provider rate-limited the request.",
        *,
        retry_at: datetime,
    ) -> None:
        super().__init__(message)
        self.retry_at = retry_at


class PermanentError(ConnectorError):
    """Raised when retrying the operation cannot succeed."""
