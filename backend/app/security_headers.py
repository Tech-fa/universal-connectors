from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.settings import Settings, load_settings

APP_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self'; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)
DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "img-src 'self' data: https://cdn.jsdelivr.net https://fastapi.tiangolo.com https://cdn.redoc.ly; "
    "font-src 'self' https://fonts.gstatic.com; "
    "connect-src 'self'; "
    "worker-src 'self' blob:; "
    "frame-ancestors 'none'"
)
HSTS_VALUE = "max-age=31536000; includeSubDomains"
REFERRER_POLICY = "strict-origin-when-cross-origin"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
OAUTH_CALLBACK_PATH = re.compile(
    r"^/(?:oauth/callback|[^/]+-integration/oauth/callback)/?$"
)
CORS_ALLOW_METHODS = "GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS"
CORS_ALLOW_HEADERS = "Authorization, Content-Type, X-API-Key, X-CSRF-Token"


def public_url_is_https(settings: Settings | None = None) -> bool:
    public_url = (settings or load_settings()).PUBLIC_URL
    return urlparse(public_url).scheme.lower() == "https"


def oauth_https_allowed(settings: Settings | None = None) -> bool:
    parsed = urlparse((settings or load_settings()).PUBLIC_URL)
    if parsed.scheme.lower() == "https":
        return True
    host = (parsed.hostname or "").lower()
    return parsed.scheme.lower() == "http" and host in LOCAL_HOSTS


def is_oauth_callback_path(path: str) -> bool:
    return OAUTH_CALLBACK_PATH.match(path) is not None


def is_docs_path(path: str) -> bool:
    return path == "/docs" or path.startswith("/docs/") or path == "/redoc" or path.startswith("/redoc/")


def _proxy_is_trusted(host: str, trusted_proxies: tuple[str, ...]) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host in trusted_proxies
    for proxy in trusted_proxies:
        try:
            if "/" in proxy:
                if address in ipaddress.ip_network(proxy, strict=False):
                    return True
            elif address == ipaddress.ip_address(proxy):
                return True
        except ValueError:
            continue
    return False


def apply_trusted_proxy(request: Request, settings: Settings | None = None) -> None:
    resolved = settings or load_settings()
    client = request.client
    if client is None or not resolved.TRUSTED_PROXIES:
        return
    if not _proxy_is_trusted(client.host, resolved.TRUSTED_PROXIES):
        return

    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        candidate = forwarded_for.split(",")[0].strip()
        if candidate:
            request.scope["client"] = (candidate, 0)

    forwarded_proto = request.headers.get("x-forwarded-proto")
    if forwarded_proto:
        proto = forwarded_proto.split(",")[0].strip().lower()
        if proto in {"http", "https"}:
            request.scope["scheme"] = proto


def apply_security_headers(response: Response, path: str, settings: Settings | None = None) -> None:
    resolved = settings or load_settings()
    response.headers["Content-Security-Policy"] = DOCS_CSP if is_docs_path(path) else APP_CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = REFERRER_POLICY
    if public_url_is_https(resolved):
        response.headers["Strict-Transport-Security"] = HSTS_VALUE
    elif "strict-transport-security" in response.headers:
        del response.headers["strict-transport-security"]


def _cors_origin_allowed(origin: str | None, settings: Settings) -> bool:
    return bool(origin) and origin in settings.CORS_ORIGINS


def _apply_cors_headers(response: Response, origin: str) -> None:
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Credentials"] = "true"
    response.headers["Vary"] = "Origin"
    response.headers["Access-Control-Allow-Methods"] = CORS_ALLOW_METHODS
    response.headers["Access-Control-Allow-Headers"] = CORS_ALLOW_HEADERS


def oauth_https_error(settings: Settings) -> JSONResponse:
    return JSONResponse(
        {
            "detail": (
                f"OAuth callbacks need an https PUBLIC_URL. PUBLIC_URL is {settings.PUBLIC_URL}."
            ),
            "hint": (
                "Set PUBLIC_URL to an https URL, for example https://connectors.example. "
                "TLS is terminated by the reverse proxy. "
                "http is accepted only for localhost."
            ),
        },
        status_code=400,
    )


async def security_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
    settings = load_settings()
    apply_trusted_proxy(request, settings)
    path = request.url.path
    origin = request.headers.get("origin")
    allowed_origin = _cors_origin_allowed(origin, settings)

    if is_oauth_callback_path(path) and not oauth_https_allowed(settings):
        response: Response = oauth_https_error(settings)
        if allowed_origin and origin is not None:
            _apply_cors_headers(response, origin)
        apply_security_headers(response, path, settings)
        return response

    if (
        request.method == "OPTIONS"
        and allowed_origin
        and origin is not None
        and request.headers.get("access-control-request-method")
    ):
        response = Response(status_code=204)
        _apply_cors_headers(response, origin)
        apply_security_headers(response, path, settings)
        return response

    response = await call_next(request)
    if allowed_origin and origin is not None:
        _apply_cors_headers(response, origin)
    apply_security_headers(response, path, settings)
    return response
