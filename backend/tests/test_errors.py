from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer, running_key_api

from conftest import REPO_ROOT

SECRET_TEXT = "exception-text-uc43"
KEYS = {"code", "message", "hint", "details", "request_id"}


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


@pytest.fixture
def crashing(api: KeyApi, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A client for which GET /api/connectors raises. The server answers instead of the test."""

    def broken() -> None:
        raise RuntimeError(SECRET_TEXT)

    monkeypatch.setattr("app.main.enabled_connectors", broken)
    return TestClient(api.admin.app, raise_server_exceptions=False)


def error_of(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    from app.errors import ERROR_CODES

    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    error: dict[str, Any] = body["error"]
    assert set(error) == KEYS
    assert error["code"] == code
    assert code in ERROR_CODES
    assert error["message"] and error["hint"]
    assert error["request_id"] == response.headers["X-Request-Id"]
    return error


def test_error_shape(api: KeyApi, crashing: TestClient) -> None:
    reader = bearer(api.create_key())
    manager = bearer(api.create_key("all", ("manage",)))
    client = api.anonymous

    body = {"settings": "not-an-object"}
    invalid = client.post("/api/integrations", json=body, headers=manager)
    error = error_of(invalid, 422, "validation_failed")
    assert [set(item) for item in error["details"]] == [{"field", "message"}] * 2
    assert {item["field"] for item in error["details"]} == {"connector_slug", "settings"}

    unknown = client.get("/api/no-such-path", headers=reader)
    assert error_of(unknown, 404, "not_found")["details"] is None

    refused = client.post("/api/integrations", json=body, headers=reader)
    assert error_of(refused, 403, "scope_missing")["details"] == {"missing_scope": "manage"}

    failed = crashing.get("/api/connectors", headers=reader)
    error_of(failed, 500, "internal_error")
    assert SECRET_TEXT not in failed.text
    assert "RuntimeError" not in failed.text


def test_request_id(api: KeyApi, crashing: TestClient) -> None:
    reader = bearer(api.create_key())
    for client, path, status in (
        (api.anonymous, "/api/integrations", 200),
        (api.anonymous, "/api/no-such-path", 404),
        (crashing, "/api/connectors", 500),
    ):
        made = client.get(path, headers=reader)
        assert made.status_code == status
        assert uuid.UUID(made.headers["X-Request-Id"])

        sent = client.get(path, headers={**reader, "X-Request-Id": f"req-{status}"})
        assert sent.headers.get_list("X-Request-Id") == [f"req-{status}"]
        if status != 200:
            assert made.json()["error"]["request_id"] == made.headers["X-Request-Id"]
            assert sent.json()["error"]["request_id"] == f"req-{status}"

    # Responses outside the management API have one too.
    for path in ("/api/health", "/openapi.json", "/docs/none", "/demo-integration/x/ping"):
        assert api.anonymous.get(path).headers["X-Request-Id"]

    # The id in the response finds the call in the log.
    logged = {row["request_id"]: row["status"] for row in api.admin.get("/api/call-log").json()["items"]}
    assert (logged["req-200"], logged["req-404"], logged["req-500"]) == (200, 404, 500)


def test_existing_refusals_use_the_shape(api: KeyApi) -> None:
    demo_id = api.create_integration("demo")
    key = bearer(api.create_key("all", ("read", "write", "manage")))
    client = api.anonymous
    missing = uuid.uuid4()

    refused = client.get("/api/keys")
    error_of(refused, 401, "invalid_api_key")
    assert refused.headers["WWW-Authenticate"] == "Bearer"
    error_of(api.admin.post("/api/keys", json={}), 403, "invalid_csrf_token")
    credentials = {"email": "admin@example.com", "password": "wrong"}
    error_of(client.post("/api/auth/sign-in", json=credentials), 401, "invalid_credentials")
    error_of(client.post("/api/auth/setup", json=credentials), 409, "setup_already_complete")

    error_of(api.admin.get(f"/api/keys/{missing}"), 404, "api_key_not_found")
    for path, code in (
        ("/api/connectors/none", "connector_not_found"),
        (f"/demo-integration/{missing}/ping", "integration_not_found"),
        (f"/demo-integration/{demo_id}/none", "not_found"),
        ("/docs/none", "not_found"),
    ):
        error_of(client.get(path, headers=key), 404, code)
    error_of(client.post(f"/api/integrations/{missing}/test", headers=key), 404, "integration_not_found")
    unknown = {"connector_slug": "none", "settings": {}}
    error_of(client.post("/api/integrations", json=unknown, headers=key), 404, "connector_not_found")
    blank = {"name": " ", "scopes": {"integrations": "all", "permissions": ["read"]}}
    error_of(api.admin.post("/api/keys", json=blank, headers=api.csrf), 400, "invalid_request")


def test_unknown_path_and_wrong_method_differ(api: KeyApi) -> None:
    key = bearer(api.create_key("all", ("read", "write", "manage")))
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        error_of(api.anonymous.request(method, "/api/none", headers=key), 404, "not_found")
    error_of(api.anonymous.post("/api/connectors", headers=key), 405, "method_not_allowed")
    error_of(api.anonymous.put("/api/integrations", headers=key), 405, "method_not_allowed")
    error_of(api.anonymous.post("/not-an-api-path"), 405, "method_not_allowed")


def test_validation_details_name_the_field_and_hide_the_input(api: KeyApi) -> None:
    key = bearer(api.create_key("all", ("read", "manage")))
    client = api.anonymous

    broken = api.admin.post(
        "/api/keys",
        content=b'{"name": ',
        headers={**api.csrf, "Content-Type": "application/json"},
    )
    [problem] = error_of(broken, 422, "validation_failed")["details"]
    assert problem["field"] == "body"

    in_query = client.get("/api/call-log", params={"status": SECRET_TEXT}, headers=key)
    [problem] = error_of(in_query, 422, "validation_failed")["details"]
    assert problem["field"] == "status"
    assert SECRET_TEXT not in in_query.text

    in_path = api.admin.get("/api/keys/x")
    [problem] = error_of(in_path, 422, "validation_failed")["details"]
    assert problem["field"] == "key_id"

    settings = {"account_name": "a", "api_token": "t", "region": "us", "notes": "a\x00b"}
    stored = client.post("/api/integrations", json={"connector_slug": "demo", "settings": settings}, headers=key)
    [problem] = error_of(stored, 422, "validation_failed")["details"]
    assert problem["field"] == "settings"


@pytest.mark.parametrize(
    ("status", "detail", "code", "message", "details"),
    [
        (404, None, "not_found", "There is nothing at this path.", None),
        (409, "Already sent", "conflict", "Already sent", None),
        (418, "Teapot", "invalid_request", "Teapot", None),
        (502, "Provider failed", "internal_error", "Provider failed", None),
        (400, {"reason": "x"}, "invalid_request", "The request is not valid.", {"reason": "x"}),
    ],
)
def test_http_exception_from_a_connector(
    status: int, detail: Any, code: str, message: str, details: Any
) -> None:
    from fastapi import FastAPI, HTTPException

    from app.errors import install_error_handlers

    app = FastAPI()
    install_error_handlers(app)

    @app.get("/")
    def refuse() -> None:
        raise HTTPException(status, detail)

    error = error_of(TestClient(app).get("/"), status, code)
    assert (error["message"], error["details"]) == (message, details)


def test_codes_are_documented(api: KeyApi) -> None:
    from app.errors import ERROR_CODES

    page = (REPO_ROOT / "docs/knowledge/api-responses.md").read_text()
    documented = re.findall(r"^\| `([a-z_]+)` \| (\d{3}) \|", page, re.MULTILINE)
    assert sorted(documented) == sorted((code, str(known.status)) for code, known in ERROR_CODES.items())
    assert all(re.fullmatch(r"[a-z]+(_[a-z]+)*", code) for code in ERROR_CODES)

    # The API description shows the same shape, not FastAPI's own validation error.
    description = api.anonymous.get("/openapi.json").json()
    assert "HTTPValidationError" not in description["components"]["schemas"]
    assert set(description["components"]["schemas"]["ErrorDetail"]["required"]) == KEYS
    assert "default" in description["paths"]["/api/keys"]["get"]["responses"]
