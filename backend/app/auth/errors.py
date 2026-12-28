"""Authentication and scope errors."""

from __future__ import annotations

from uuid import UUID

from app.errors import ApiError


class ApiAuthError(ApiError):
    """The API key, or the lack of one, refused with 401."""

    def __init__(self, code: str, *, api_key_id: UUID | None = None) -> None:
        super().__init__(code, headers={"WWW-Authenticate": "Bearer"})
        # The refused key, for the call log only. It is not sent to the caller.
        self.api_key_id = api_key_id


def invalid_api_key() -> ApiAuthError:
    return ApiAuthError("invalid_api_key")


def scope_missing(scope: str) -> ApiError:
    return ApiError(
        "scope_missing",
        f"The API key is missing the scope {scope}.",
        details={"missing_scope": scope},
    )
