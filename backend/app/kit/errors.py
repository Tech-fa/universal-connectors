"""Errors connectors raise through the kit."""

from __future__ import annotations


class ConnectorError(Exception):
    """Base error for connector failures."""


class AuthError(ConnectorError):
    """Raised when provider credentials are missing or rejected."""


class RetryableError(ConnectorError):
    """Raised when the connector should retry the operation."""


class PermanentError(ConnectorError):
    """Raised when retrying the operation cannot succeed."""
