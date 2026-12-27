from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import reset_database, settings_environ

HTTPS_PUBLIC_URL = "https://connectors.example"
HTTP_PUBLIC_URL = "http://connectors.example"
LOCAL_PUBLIC_URL = "http://localhost:8000"
OTHER_ORIGIN = "https://other.example"
OAUTH_CALLBACK_PATH = "/gmail-integration/oauth/callback"

REQUIRED_HEADERS = (
    "content-security-policy",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
)


def _apply_env(env: dict[str, str]) -> None:
    os.environ.update(env)
    from app.settings import reset_settings_cache

    reset_settings_cache()


@pytest.fixture
def security_env(postgres_database: str) -> Iterator[dict[str, str]]:
    reset_database(postgres_database)
    env = settings_environ()
    env["DATABASE_URL"] = postgres_database
    env.pop("ADMIN_EMAIL", None)
    env.pop("ADMIN_PASSWORD", None)
    env.pop("CORS_ORIGINS", None)
    env.pop("TRUSTED_PROXIES", None)
    previous = {
        key: os.environ.get(key)
        for key in list(env) + ["ADMIN_EMAIL", "ADMIN_PASSWORD", "CORS_ORIGINS", "TRUSTED_PROXIES"]
    }
    os.environ.update(env)
    os.environ.pop("ADMIN_EMAIL", None)
    os.environ.pop("ADMIN_PASSWORD", None)
    os.environ.pop("CORS_ORIGINS", None)
    os.environ.pop("TRUSTED_PROXIES", None)

    from app.auth.rate_limit import reset_rate_limit
    from app.settings import reset_settings_cache

    reset_settings_cache()
    reset_rate_limit()
    try:
        yield env
    finally:
        reset_settings_cache()
        reset_rate_limit()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _client() -> TestClient:
    from app.main import app

    return TestClient(app)


def _assert_security_headers(response: Any, *, https: bool) -> None:
    for header in REQUIRED_HEADERS:
        assert header in response.headers, f"missing {header} on {response.request.url}"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"].upper() == "DENY"
    csp = response.headers["content-security-policy"]
    assert "frame-ancestors" in csp
    if https:
        assert "strict-transport-security" in response.headers
        assert "max-age=" in response.headers["strict-transport-security"]
    else:
        assert "strict-transport-security" not in response.headers


def test_headers(security_env: dict[str, str]) -> None:
    paths = ("/", "/api/health", "/docs")
    _apply_env({**security_env, "PUBLIC_URL": HTTPS_PUBLIC_URL})
    with _client() as client:
        for path in paths:
            response = client.get(path)
            _assert_security_headers(response, https=True)
            if path == "/":
                assert "'unsafe-inline'" not in response.headers["content-security-policy"]
            if path == "/docs":
                docs_csp = response.headers["content-security-policy"]
                assert "cdn.jsdelivr.net" in docs_csp
        redoc = client.get("/redoc")
        _assert_security_headers(redoc, https=True)
        redoc_csp = redoc.headers["content-security-policy"]
        assert "cdn.jsdelivr.net" in redoc_csp
        assert "cdn.redoc.ly" in redoc_csp

    _apply_env({**security_env, "PUBLIC_URL": HTTP_PUBLIC_URL})
    with _client() as client:
        for path in paths:
            response = client.get(path)
            _assert_security_headers(response, https=False)


def test_cors(security_env: dict[str, str]) -> None:
    preflight = {
        "Origin": OTHER_ORIGIN,
        "Access-Control-Request-Method": "GET",
    }
    _apply_env(security_env)
    with _client() as client:
        denied = client.options("/api/health", headers=preflight)
        assert "access-control-allow-origin" not in denied.headers

    _apply_env({**security_env, "CORS_ORIGINS": OTHER_ORIGIN})
    with _client() as client:
        allowed = client.options("/api/health", headers=preflight)
        assert allowed.headers.get("access-control-allow-origin") == OTHER_ORIGIN
        assert "X-API-Key" in allowed.headers["access-control-allow-headers"]


def test_https_needed(security_env: dict[str, str]) -> None:
    _apply_env({**security_env, "PUBLIC_URL": HTTP_PUBLIC_URL})
    with _client() as client:
        response = client.get(OAUTH_CALLBACK_PATH)
        assert response.status_code >= 400
        body = response.text
        assert "PUBLIC_URL" in body
        payload = response.json()
        hint = payload.get("hint") or payload.get("detail")
        assert hint
        combined = body.lower()
        assert "https" in combined
        assert "public_url" in combined

    _apply_env({**security_env, "PUBLIC_URL": LOCAL_PUBLIC_URL})
    with _client() as client:
        local = client.get(OAUTH_CALLBACK_PATH)
        local_body = local.text
        assert not (
            local.status_code >= 400
            and "PUBLIC_URL" in local_body
            and "https" in local_body.lower()
            and "hint" in local_body.lower()
        )


def test_cors_wildcard_refused() -> None:
    from test_settings import isolated_environ, valid_values

    from app.settings import SettingsError, load_settings

    with pytest.raises(SettingsError) as raised:
        load_settings(
            environ=isolated_environ(valid_values(CORS_ORIGINS="*")),
            env_file=None,
        )
    assert raised.value.variable == "CORS_ORIGINS"
    assert "*" in str(raised.value)


def test_forwarded_headers_need_trusted_proxy(security_env: dict[str, str]) -> None:
    from starlette.requests import Request

    from app.auth.service import client_ip

    _apply_env(security_env)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/health",
        "raw_path": b"/api/health",
        "query_string": b"",
        "headers": [
            (b"x-forwarded-for", b"203.0.113.10"),
            (b"x-forwarded-proto", b"https"),
        ],
        "client": ("198.51.100.20", 1234),
        "server": ("127.0.0.1", 8000),
    }
    request = Request(scope)
    from app.security_headers import apply_trusted_proxy

    apply_trusted_proxy(request)
    assert client_ip(request) == "198.51.100.20"
    assert request.url.scheme == "http"

    _apply_env({**security_env, "TRUSTED_PROXIES": "198.51.100.20"})
    trusted_scope = dict(scope)
    trusted_scope["headers"] = list(scope["headers"])
    trusted_scope["client"] = ("198.51.100.20", 1234)
    trusted_request = Request(trusted_scope)
    apply_trusted_proxy(trusted_request)
    assert client_ip(trusted_request) == "203.0.113.10"
    assert trusted_request.url.scheme == "https"
