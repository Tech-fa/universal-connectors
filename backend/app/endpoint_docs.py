"""What a route says about itself, for the API description.

A route writes only what the code cannot tell: what it does, when to use it, its side effects and
its own error codes. ``app.openapi`` adds the access rules, the idempotency text and the common
error codes from the route's dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from app.errors import ERROR_CODES

DOCS_KEY = "x-endpoint-docs"  # removed from the finished document


def endpoint_docs(
    *,
    summary: str,
    what: str,
    when: str,
    side_effects: str,
    errors: Mapping[str, str] | None = None,
    response: type[BaseModel] | None = None,
    response_description: str = "The call succeeded.",
    status_code: int = 200,
    request_example: Any = None,
    response_example: Any = None,
) -> dict[str, Any]:
    """Return keyword arguments for a route decorator: ``@router.get("/x", **endpoint_docs(...))``.

    ``errors`` maps each error code the handler itself can return to when that happens.
    ``response`` describes the answer without changing it. Leave it out when the route's return
    annotation is already a model. The examples are built from the field examples when left out.
    """

    unknown = sorted(set(errors or {}) - set(ERROR_CODES))
    if unknown:
        raise ValueError(f"Unknown error codes: {', '.join(unknown)}")
    arguments: dict[str, Any] = {
        "summary": summary,
        "status_code": status_code,
        "response_description": response_description,
        "openapi_extra": {
            DOCS_KEY: {
                "what": what,
                "when": when,
                "side_effects": side_effects,
                "errors": dict(errors or {}),
                "request_example": request_example,
                "response_example": response_example,
            }
        },
    }
    if response is not None:
        arguments["response_model"] = None
        arguments["responses"] = {status_code: {"model": response, "description": response_description}}
    return arguments
