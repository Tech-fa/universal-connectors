from __future__ import annotations

import hmac
import re

from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.auth.api_keys import authenticate_api_key, presented_key
from app.auth.errors import ApiAuthError, invalid_api_key
from app.auth.service import CSRF_HEADER, load_session
from app.errors import ApiError, error_response

INTEGRATION_PATH = re.compile(r"^/[^/]+-integration(?:/|$)")
# The docs of one integration. A browser opens them, so they also accept the web session.
INTEGRATION_DOCS_PATH = re.compile(r"/[^/]+-integration/[^/]+/(?:openapi\.json|docs)")
# The MCP endpoint. An agent sends its key; a web session does not open it.
MCP_PATH = "/mcp"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_API = {
    ("GET", "/api/health"),
    ("GET", "/api/auth/session"),
    ("POST", "/api/auth/sign-in"),
    ("POST", "/api/auth/setup"),
    ("POST", "/api/auth/invite"),
    ("POST", "/api/auth/accept-invite"),
    ("GET", "/api/oauth/callback"),
}
# Accounts and API keys stay in the web app. A key cannot use them.
SESSION_ONLY = {
    ("POST", "/api/auth/setup"),
    ("POST", "/api/auth/invite"),
    ("POST", "/api/auth/accept-invite"),
    ("POST", "/api/auth/password"),
    ("POST", "/api/auth/sign-in"),
    ("POST", "/api/auth/sign-out"),
}
SESSION_ONLY_PREFIXES = ("/api/keys", "/api/people")


def needs_session(method: str, path: str) -> bool:
    """True when this call is reserved for a signed-in person."""

    if any(path == prefix or path.startswith(f"{prefix}/") for prefix in SESSION_ONLY_PREFIXES):
        return True
    return (method, path) in SESSION_ONLY


def is_integration_docs_path(path: str) -> bool:
    return INTEGRATION_DOCS_PATH.fullmatch(path) is not None


def _normalized_path(path: str) -> str:
    if path != "/" and path.endswith("/"):
        return path.rstrip("/")
    return path


async def auth_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
    path = _normalized_path(request.url.path)
    takes_key_only = path == MCP_PATH or INTEGRATION_PATH.match(path) is not None
    if not takes_key_only and not path.startswith("/api"):
        return await call_next(request)

    # A key that was sent decides the request, even when the browser also has a session.
    # No CSRF check: a browser never adds these headers by itself.
    full_key = presented_key(request)
    if full_key is not None and needs_session(request.method, path):
        try:
            request.state.api_key = await run_in_threadpool(authenticate_api_key, full_key)
        except ApiAuthError as exc:
            request.state.api_key_id = exc.api_key_id
            return error_response(request, exc)
        request.state.api_key_id = request.state.api_key.id
        return error_response(
            request,
            ApiError("forbidden", "This call needs a signed-in session.", hint="Sign in to the web app."),
        )

    if (request.method, path) in PUBLIC_API:
        return await call_next(request)

    if full_key is not None:
        try:
            request.state.api_key = await run_in_threadpool(authenticate_api_key, full_key)
        except ApiAuthError as exc:
            request.state.api_key_id = exc.api_key_id
            return error_response(request, exc)
        request.state.api_key_id = request.state.api_key.id
        return await call_next(request)

    # The web session is for the management API and the docs of an integration. Connector endpoints and MCP
    # need a key.
    # The scope has the path that the router matches.
    is_docs = request.method == "GET" and is_integration_docs_path(request.scope["path"])
    auth_session = load_session(request) if is_docs or not takes_key_only else None
    if auth_session is None:
        return error_response(request, invalid_api_key())

    if request.method not in SAFE_METHODS:
        provided = request.headers.get(CSRF_HEADER, "")
        if not provided or not hmac.compare_digest(provided, auth_session.csrf_token):
            return error_response(request, ApiError("invalid_csrf_token"))

    request.state.auth_session = auth_session
    return await call_next(request)
