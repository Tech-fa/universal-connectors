"""The one JSON shape of every API error, and the list of error codes.

Raise ``ApiError`` with a code from ``ERROR_CODES``. A new code needs a line there and in
``docs/knowledge/api-responses.md``. Callers branch on codes, so an existing one never changes.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.logging import redact_value

REQUEST_ID_HEADER = "X-Request-Id"


@dataclass(frozen=True)
class ErrorCode:
    status: int
    message: str  # used when the error has no message of its own
    hint: str  # what the caller does next, unless the error gives a more exact hint


ERROR_CODES: dict[str, ErrorCode] = {
    "invalid_request": ErrorCode(
        400, "The request is not valid.", "Correct the request as the message says, then send it again."
    ),
    "invalid_limit": ErrorCode(
        400, "The limit is out of range.", "Send a limit from 1 to 500, or leave it out to get 50 items."
    ),
    "invalid_cursor": ErrorCode(
        400,
        "The cursor is not valid.",
        "Send next_cursor from the previous page unchanged, or leave cursor out to start at the first page.",
    ),
    "invalid_invite": ErrorCode(
        400,
        "The invite link does not work. It was used, cancelled or replaced, has expired, or is not complete.",
        "Copy the whole link again, or ask an admin for a new invite.",
    ),
    "https_required": ErrorCode(
        400,
        "OAuth callbacks need an https PUBLIC_URL.",
        "Set PUBLIC_URL to an https URL, for example https://connectors.example. "
        "TLS is terminated by the reverse proxy. http is accepted only for localhost.",
    ),
    "unauthorized": ErrorCode(
        401, "The call is not authenticated.", "Send valid credentials, then try again."
    ),
    "invalid_api_key": ErrorCode(
        401,
        "The API key is missing or not valid.",
        "Send a valid API key as 'Authorization: Bearer <key>' or in the X-API-Key header.",
    ),
    "expired_api_key": ErrorCode(
        401, "The API key has expired.", "Ask an admin to create a new API key, and use that one."
    ),
    "revoked_api_key": ErrorCode(
        401, "The API key was revoked.", "Ask an admin for the replacement key, and use that one."
    ),
    "invalid_credentials": ErrorCode(
        401, "The email or password is not correct.", "Check the email and password, then sign in again."
    ),
    "forbidden": ErrorCode(
        403, "The call is not allowed.", "Do not repeat the call. Ask an admin for access."
    ),
    "invalid_csrf_token": ErrorCode(
        403,
        "The CSRF token is missing or not valid.",
        "Send csrf_token from GET /api/auth/session in the X-CSRF-Token header.",
    ),
    "scope_missing": ErrorCode(
        403,
        "The API key is missing a scope.",
        "Use an API key that has the scope in details.missing_scope, or ask an admin to create one.",
    ),
    "provider_scope_missing": ErrorCode(
        403,
        "The provider did not grant a required scope.",
        "Connect the account again and grant the scope named in details.missing_scope.",
    ),
    "not_found": ErrorCode(
        404, "There is nothing at this path.", "Check the path against the API description at /openapi.json."
    ),
    "api_key_not_found": ErrorCode(
        404, "API key not found.", "Get the ids of your API keys from GET /api/keys."
    ),
    "connector_not_found": ErrorCode(
        404, "Connector not found.", "Get the slugs of the enabled connectors from GET /api/connectors."
    ),
    "integration_not_found": ErrorCode(
        404,
        "Integration not found.",
        "Check the integration id, and that the integration belongs to the connector in the path.",
    ),
    "method_not_allowed": ErrorCode(
        405,
        "This path does not accept this HTTP method.",
        "See /openapi.json for the methods of this path.",
    ),
    "person_not_found": ErrorCode(
        404, "Person not found.", "Get the ids of the people from GET /api/people."
    ),
    "conflict": ErrorCode(
        409,
        "The call does not fit the current state.",
        "Read the current state, then decide whether the call is still needed.",
    ),
    "idempotency_key_reused": ErrorCode(
        409,
        "This Idempotency-Key was already used with a different body.",
        "Send a new Idempotency-Key, or repeat the original body.",
    ),
    "idempotency_in_progress": ErrorCode(
        409,
        "A request with this Idempotency-Key is still running.",
        "Wait, then send the same key and body again.",
    ),
    "integration_paused": ErrorCode(
        409, "The integration is paused.", "Ask an admin to resume the integration, then try again."
    ),
    "integration_not_ready": ErrorCode(
        409,
        "The integration is not ready.",
        "Finish the form or complete the provider connection, then try again.",
    ),
    "integration_disconnected": ErrorCode(
        409,
        "The integration is disconnected.",
        "Ask an admin to connect the integration again, then try again.",
    ),
    "integration_deleting": ErrorCode(
        409,
        "The integration is being deleted.",
        "Wait until the delete finishes. The integration cannot be used again.",
    ),
    "last_admin": ErrorCode(
        409,
        "The last admin cannot be removed.",
        "Invite another person first. When they have joined, try again.",
    ),
    "setup_already_complete": ErrorCode(
        409, "Setup is already complete.", "Sign in with the existing admin account."
    ),
    "validation_failed": ErrorCode(
        422,
        "The request has fields that are missing or not valid.",
        "Correct each field listed in details, then send the request again.",
    ),
    "payload_too_large": ErrorCode(
        413,
        "The request is too large.",
        "Send a smaller body.",
    ),
    "rate_limited": ErrorCode(429, "Too many calls.", "Wait, then try again."),
    "internal_error": ErrorCode(
        500,
        "The server could not complete the call.",
        "Try again later. If it fails again, give request_id to the admin of this install.",
    ),
    "service_unavailable": ErrorCode(
        503, "The service is not available now.", "Wait, then try again."
    ),
}

# For HTTPException, which has a status but no code. Other statuses become invalid_request (4xx)
# or internal_error (5xx).
_CODE_FOR_STATUS = {
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    429: "rate_limited",
    503: "service_unavailable",
}
_STATUS_PHRASES = {status.phrase for status in HTTPStatus}


class ErrorDetail(BaseModel):
    code: str = Field(
        description="A fixed word for this error. Decide by this field.",
        examples=["scope_missing"],
        json_schema_extra={"enum": [*sorted(ERROR_CODES)]},
    )
    message: str = Field(
        description="What went wrong, for a person.", examples=["The API key is missing the scope manage."]
    )
    hint: str = Field(
        description="What to do next.",
        examples=["Use an API key that has the scope in details.missing_scope, or ask an admin to create one."],
    )
    details: Any = Field(
        description="More data when the code has any, otherwise null. For `validation_failed` a list of"
        " `{field, message}`. For `scope_missing` an object `{missing_scope}`. For an unknown record field an"
        " object `{allowed_fields}`.",
        examples=[{"missing_scope": "manage"}],
        json_schema_extra={"type": ["object", "array", "string", "number", "boolean", "null"]},
    )
    request_id: str = Field(
        description="The id of this call, the same as the `X-Request-Id` header. Give it to the admin when you"
        " report a problem.",
        examples=["0b0f5c1e-6b8e-4a53-9d43-3f1f6a2b7c8d"],
    )


class ErrorBody(BaseModel):
    """The body of every error, for the API description."""

    error: ErrorDetail = Field(description="What went wrong and what to do next.")


class ApiError(Exception):
    """An error for the caller. The status belongs to the code."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        hint: str | None = None,
        details: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        known = ERROR_CODES[code]
        self.code = code
        self.status_code = known.status
        self.message = message or known.message
        self.hint = hint or known.hint
        self.details = details
        self.headers = headers
        super().__init__(self.message)


def current_request_id(request: Request) -> str:
    """Return the id that ``RequestIdMiddleware`` gave this request."""

    request_id: str | None = getattr(request.state, "request_id", None)
    if request_id is None:  # an app without the middleware
        request_id = request.state.request_id = str(uuid.uuid4())
    return request_id


def error_body(request: Request, exc: ApiError) -> dict[str, Any]:
    error = {
        "code": exc.code,
        "message": redact_value(exc.message, headers=False),
        "hint": redact_value(exc.hint, headers=False),
        "details": redact_value(exc.details, headers=False),
        "request_id": current_request_id(request),
    }
    return {"error": error}


def error_response(request: Request, exc: ApiError, *, status_code: int | None = None) -> JSONResponse:
    # The middleware sets the header too, but the answer to an unhandled exception does not pass it.
    headers = {**(exc.headers or {}), REQUEST_ID_HEADER: current_request_id(request)}
    return JSONResponse(error_body(request, exc), status_code=status_code or exc.status_code, headers=headers)


async def _handle_api_error(request: Request, exc: ApiError) -> Response:
    return error_response(request, exc)


async def _handle_http_exception(request: Request, exc: HTTPException) -> Response:
    if exc.status_code < 400:
        return Response(status_code=exc.status_code, headers=exc.headers)
    code = _CODE_FOR_STATUS.get(
        exc.status_code, "internal_error" if exc.status_code >= 500 else "invalid_request"
    )
    detail: Any = exc.detail  # FastAPI's subclass allows any JSON value, not only text
    if not isinstance(detail, str):
        error = ApiError(code, details=jsonable_encoder(detail), headers=exc.headers)
    elif detail in _STATUS_PHRASES:  # "Not Found" says less than the message of the code
        error = ApiError(code, headers=exc.headers)
    else:
        error = ApiError(code, detail, headers=exc.headers)
    return error_response(request, error, status_code=exc.status_code)


def _field_name(location: tuple[int | str, ...]) -> str:
    """Drop the leading "body", "query" or "path": ("body", "scopes", 0) becomes "scopes.0"."""

    return ".".join(str(part) for part in location[1:] or location)


async def _handle_validation_error(request: Request, exc: RequestValidationError) -> Response:
    # Only the location and message: "input" and "ctx" can hold a secret that the caller sent.
    details = [
        {
            # The location of broken JSON is a character position, not a field.
            "field": "body" if error["type"] == "json_invalid" else _field_name(error["loc"]),
            "message": error["msg"],
        }
        for error in exc.errors()
    ]
    return error_response(request, ApiError("validation_failed", details=details))


async def _handle_unexpected(request: Request, _exc: Exception) -> Response:
    # The exception text can hold a secret. The server logs the exception itself.
    return error_response(request, ApiError("internal_error"))


def install_error_handlers(app: FastAPI) -> None:
    # Starlette types every handler's exception as Exception.
    app.add_exception_handler(ApiError, _handle_api_error)  # type: ignore[arg-type]
    app.add_exception_handler(HTTPException, _handle_http_exception)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _handle_validation_error)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, _handle_unexpected)
