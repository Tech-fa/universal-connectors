from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api

from conftest import FRONTEND_DIR

SESSION_COOKIE = "uc_session"
FRONTEND_SRC = FRONTEND_DIR / "src"
API_PATH = re.compile(r"""['"`](/api/[^'"`?]+)""")
CYCLE_STEPS = ("create", "change", "test", "connect", "pause", "resume", "sync", "delete")


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _manage(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("manage",)))


def _full(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read", "write", "manage")))


def _assert_ok(response: Any, step: str) -> None:
    assert response.status_code < 300, f"{step} failed: {response.status_code} {response.text}"
    cookie = response.request.headers.get("cookie", "")
    assert SESSION_COOKIE not in cookie


def test_full_cycle(api: KeyApi) -> None:
    headers = _manage(api)
    client = api.anonymous
    assert SESSION_COOKIE not in client.cookies

    created = client.post(
        "/api/integrations",
        json={"connector_slug": "demo", "name": "Parity", "settings": DEMO_SETTINGS},
        headers=headers,
    )
    _assert_ok(created, "create")
    integration_id = created.json()["id"]

    results = {
        "create": created,
        "change": client.patch(
            f"/api/integrations/{integration_id}",
            json={"name": "Parity changed"},
            headers=headers,
        ),
        "test": client.post(f"/api/integrations/{integration_id}/test", headers=headers),
        "connect": client.post(f"/api/integrations/{integration_id}/connect", headers=headers),
        "pause": client.post(f"/api/integrations/{integration_id}/pause", headers=headers),
        "resume": client.post(f"/api/integrations/{integration_id}/resume", headers=headers),
        "sync": client.post(
            f"/api/integrations/{integration_id}/sync",
            json={"resource": "message", "mode": "incremental"},
            headers=headers,
        ),
        "delete": client.delete(f"/api/integrations/{integration_id}", headers=headers),
    }
    succeeded = 0
    for step in CYCLE_STEPS:
        _assert_ok(results[step], step)
        succeeded += 1
    assert succeeded == 8


def test_keys_need_session(api: KeyApi) -> None:
    headers = _full(api)
    created = api.create_key("all", ("read",))
    client = api.anonymous

    refused = (
        client.post(
            "/api/keys",
            json={"name": "child", "scopes": {"integrations": "all", "permissions": ["read"]}},
            headers=headers,
        ),
        client.post(f"/api/keys/{created['id']}/revoke", headers=headers),
        client.post(f"/api/keys/{created['id']}/rotate", json={"grace_days": 0}, headers=headers),
    )
    assert all(response.status_code == 403 for response in refused)
    assert api.admin.get(f"/api/keys/{created['id']}").json()["status"] == "active"


def test_no_gap(api: KeyApi) -> None:
    from app.auth.middleware import needs_session
    from app.main import app

    headers = _full(api)
    client: TestClient = api.anonymous
    integration_id = api.create_integration("demo")
    key_id = api.create_key()["id"]
    missing: list[str] = []

    listed = client.get("/api/connectors", headers=headers)
    if listed.status_code != 200:
        missing.append(f"GET /api/connectors refused a key with {listed.status_code}")
    form = client.get("/api/connectors/demo", headers=headers)
    if form.status_code != 200 or not form.json().get("form_schema"):
        missing.append("GET /api/connectors/demo did not return the form")

    for route_path, methods in _api_operations(app):
        path = _fill(route_path, integration_id, key_id)
        for method in methods:
            label = f"{method} {route_path}"
            answered = client.request(method, path, headers=headers)
            if needs_session(method, route_path):
                if answered.status_code != 403:
                    missing.append(f"{label} is session-only but answered {answered.status_code}")
                continue
            if answered.status_code in {401, 403}:
                missing.append(f"{label} refused a key with {answered.status_code}")

    for called in _frontend_api_paths():
        matched = _match_frontend_path(app, called)
        if matched is None:
            missing.append(f"web app calls {called}, which is not an API route")
            continue
        method, route_path = matched
        if needs_session(method, route_path):
            continue
        answered = client.request(method, _fill(route_path, integration_id, key_id), headers=headers)
        if answered.status_code in {401, 403}:
            missing.append(f"web app calls {method} {called}, which a key cannot use")

    assert missing == [], missing


def _api_operations(app: Any) -> list[tuple[str, list[str]]]:
    operations: list[tuple[str, list[str]]] = []
    for path, item in app.openapi()["paths"].items():
        if not path.startswith("/api") or "{path" in path:
            continue
        methods = sorted(method.upper() for method in item if method.upper() not in {"HEAD", "OPTIONS", "PARAMETERS"})
        operations.append((path, methods))
    return operations


def _fill(path: str, integration_id: str, key_id: str) -> str:
    return (
        path.replace("{integration_id}", integration_id)
        .replace("{slug}", "demo")
        .replace("{key_id}", key_id)
        .replace("{id}", key_id)
    )


def _frontend_api_paths() -> list[str]:
    found: set[str] = set()
    for file in FRONTEND_SRC.rglob("*"):
        if file.suffix not in {".ts", ".vue"}:
            continue
        text = file.read_text(encoding="utf-8")
        for match in API_PATH.findall(text):
            found.add(re.sub(r"\$\{[^}]+\}", "{id}", match))
    return sorted(found)


def _match_frontend_path(app: Any, called: str) -> tuple[str, str] | None:
    wanted = called.rstrip("/") or called
    for route_path, methods in _api_operations(app):
        pattern = "^" + re.sub(r"\{[^}]+\}", r"[^/]+", route_path) + "$"
        if not re.match(pattern, wanted):
            continue
        if wanted in {"/api/auth/sign-in", "/api/auth/setup", "/api/auth/sign-out", "/api/keys"}:
            return "POST", route_path
        if wanted.endswith("/revoke") or wanted.endswith("/rotate"):
            return "POST", route_path
        if "GET" in methods:
            return "GET", route_path
        if methods:
            return methods[0], route_path
    return None
