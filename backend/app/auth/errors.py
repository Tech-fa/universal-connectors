"""Authentication and scope errors, and the JSON body they are sent as."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from starlette.requests import Request
from starlette.responses import JSONResponse


class ApiAuthError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        *,
        api_key_id: UUID | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        # The refused key, for the call log only. It is not sent to the caller.
        self.api_key_id = api_key_id


def invalid_api_key(message: str = "The API key is missing or not valid.") -> ApiAuthError:
    return ApiAuthError(401, "invalid_api_key", message)


def scope_missing(scope: str) -> ApiAuthError:
    return ApiAuthError(
        403,
        "scope_missing",
        f"The API key is missing the scope {scope}.",
        {"missing_scope": scope},
    )


def error_response(exc: ApiAuthError) -> JSONResponse:
    error: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.details is not None:
        error["details"] = exc.details
    headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
    return JSONResponse({"error": error}, status_code=exc.status_code, headers=headers)


async def api_auth_error_handler(_request: Request, exc: ApiAuthError) -> JSONResponse:
    return error_response(exc)
