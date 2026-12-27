from __future__ import annotations

import hmac

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.auth.service import CSRF_HEADER, load_session

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_API = {
    ("GET", "/api/health"),
    ("GET", "/api/auth/session"),
    ("POST", "/api/auth/sign-in"),
    ("POST", "/api/auth/setup"),
}


def _normalized_path(path: str) -> str:
    if path != "/" and path.endswith("/"):
        return path.rstrip("/")
    return path


async def auth_middleware(request: Request, call_next) -> Response:
    path = _normalized_path(request.url.path)
    if not path.startswith("/api"):
        return await call_next(request)

    if (request.method, path) in PUBLIC_API:
        return await call_next(request)

    auth_session = load_session(request)
    if auth_session is None:
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)

    if request.method not in SAFE_METHODS:
        provided = request.headers.get(CSRF_HEADER, "")
        if not provided or not hmac.compare_digest(provided, auth_session.csrf_token):
            return JSONResponse({"detail": "CSRF token missing or invalid"}, status_code=403)

    request.state.auth_session = auth_session
    return await call_next(request)
