from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api

DEMO_BODY = {"connector_slug": "demo", "settings": DEMO_SETTINGS}


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


@pytest.fixture
def connector_api(api: KeyApi) -> TestClient:
    """Connector and management routes that do not exist yet, guarded as later ones will be."""

    from app.auth import auth_middleware
    from app.auth.errors import ApiAuthError, api_auth_error_handler
    from app.auth.scopes import require_integration

    app = FastAPI()
    app.middleware("http")(auth_middleware)
    app.add_exception_handler(ApiAuthError, api_auth_error_handler)  # type: ignore[arg-type]  # Starlette types exc as Exception

    def answer(integration_id: uuid.UUID) -> dict[str, str]:
        return {"id": str(integration_id)}

    routes = [
        ("GET", "/demo-integration/{integration_id}/messages", "read"),
        ("POST", "/demo-integration/{integration_id}/messages", "write"),
        ("PATCH", "/api/integrations/{integration_id}", "manage"),
        ("POST", "/api/integrations/{integration_id}/pause", "manage"),
        ("DELETE", "/api/integrations/{integration_id}", "manage"),
    ]
    for method, path, permission in routes:
        guard = Depends(require_integration(permission))  # type: ignore[arg-type]
        app.add_api_route(path, answer, methods=[method], dependencies=[guard])
    return TestClient(app)


def _assert_missing(response: Any, scope: str) -> None:
    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "scope_missing"
    assert scope in error["message"]
    assert error["details"]["missing_scope"] == scope


def test_scope_allows(api: KeyApi, connector_api: TestClient) -> None:
    demo_id = api.create_integration("demo")
    client = api.anonymous

    # Each kind of reach: everything, a list of ids, every integration of a connector.
    for reach in ("all", [demo_id], [demo_id.upper()], "demo"):
        read = bearer(api.create_key(reach, ("read",)))
        write = bearer(api.create_key(reach, ("write",)))
        manage = bearer(api.create_key(reach, ("manage",)))

        assert client.get("/api/connectors", headers=read).status_code == 200
        assert client.get("/api/connectors/demo", headers=read).status_code == 200
        messages = f"/demo-integration/{demo_id}/messages"
        assert connector_api.get(messages, headers=read).status_code == 200
        assert connector_api.post(messages, headers=write).status_code == 200

        tested = client.post(f"/api/integrations/{demo_id}/test", headers=manage)
        assert tested.status_code == 200
        assert tested.json() == {"ok": True}
        target = f"/api/integrations/{demo_id}"
        assert connector_api.patch(target, headers=manage).status_code == 200
        assert connector_api.post(f"{target}/pause", headers=manage).status_code == 200
        assert connector_api.delete(target, headers=manage).status_code == 200

        # No connector router is mounted yet, so an allowed call gets the normal 404.
        assert client.get(messages, headers=read).status_code == 404
        assert client.post(messages, headers=write).status_code == 404

    for reach in ("all", "demo"):
        manage = bearer(api.create_key(reach, ("manage",)))
        assert client.post("/api/integrations", json=DEMO_BODY, headers=manage).status_code == 200
        unknown = f"/api/integrations/{uuid.uuid4()}/test"
        assert client.post(unknown, headers=manage).status_code == 404


def test_scope_missing(api: KeyApi, connector_api: TestClient) -> None:
    demo_id = api.create_integration("demo")
    extra_id = api.create_integration("extra")
    client = api.anonymous
    test_url = f"/api/integrations/{demo_id}/test"
    messages = f"/demo-integration/{demo_id}/messages"

    # Permission.
    no_manage = bearer(api.create_key("all", ("read", "write")))
    _assert_missing(client.post(test_url, headers=no_manage), "manage")
    _assert_missing(client.post("/api/integrations", json=DEMO_BODY, headers=no_manage), "manage")
    for method, path in (("PATCH", ""), ("POST", "/pause"), ("DELETE", "")):
        url = f"/api/integrations/{demo_id}{path}"
        _assert_missing(connector_api.request(method, url, headers=no_manage), "manage")

    no_read = bearer(api.create_key("all", ("write", "manage")))
    _assert_missing(client.get("/api/connectors", headers=no_read), "read")
    _assert_missing(client.get("/api/connectors/demo", headers=no_read), "read")
    no_write = bearer(api.create_key("all", ("read", "manage")))
    for guarded in (client, connector_api):
        _assert_missing(guarded.get(messages, headers=no_read), "read")
        _assert_missing(guarded.post(messages, headers=no_write), "write")

    # Reach.
    every = ("read", "write", "manage")
    by_id = bearer(api.create_key([demo_id], every))
    by_connector = bearer(api.create_key("demo", every))
    extra_test = f"/api/integrations/{extra_id}/test"
    extra_messages = f"/demo-integration/{extra_id}/messages"
    for limited in (by_id, by_connector):
        _assert_missing(client.post(extra_test, headers=limited), f"integration:{extra_id}")
        _assert_missing(
            connector_api.get(extra_messages, headers=limited), f"integration:{extra_id}"
        )
        extra_body = {"connector_slug": "extra", "settings": {"title": "x"}}
        _assert_missing(
            client.post("/api/integrations", json=extra_body, headers=limited), "connector:extra"
        )
    _assert_missing(
        client.post("/api/integrations", json=DEMO_BODY, headers=by_id), "connector:demo"
    )
    _assert_missing(
        client.get("/extra-integration/x/messages", headers=by_connector), "connector:extra"
    )


def test_key_management_by_key(api: KeyApi) -> None:
    client = api.anonymous
    manage = api.create_key("all", ("read", "manage"))
    reader = bearer(api.create_key("all", ("read",)))
    limited = bearer(api.create_key("demo", ("read", "manage")))
    writer = api.create_key("all", ("write",))

    def body(*permissions: str) -> dict[str, Any]:
        return {"name": "child", "scopes": {"integrations": "all", "permissions": permissions}}

    assert client.get("/api/keys", headers=reader).status_code == 200
    _assert_missing(client.post("/api/keys", json=body("read"), headers=reader), "manage")
    _assert_missing(client.get("/api/keys", headers=limited), "integrations:all")
    _assert_missing(client.post("/api/keys", json=body("read"), headers=limited), "integrations:all")

    headers = bearer(manage)
    assert client.post("/api/keys", json=body("read"), headers=headers).status_code == 201
    # A key cannot get a permission it lacks, by creating a key or by rotating another one.
    _assert_missing(client.post("/api/keys", json=body("read", "write"), headers=headers), "write")
    rotate = f"/api/keys/{writer['id']}/rotate"
    _assert_missing(client.post(rotate, json={"grace_days": 0}, headers=headers), "write")
    assert client.get(f"/api/keys/{writer['id']}", headers=headers).json()["status"] == "active"

    own = f"/api/keys/{manage['id']}/rotate"
    assert client.post(own, json={"grace_days": 1}, headers=headers).status_code == 200
    assert client.post(f"/api/keys/{writer['id']}/revoke", headers=headers).status_code == 200


def test_unauthenticated_scope_check_fails_closed() -> None:
    from starlette.requests import Request

    from app.auth.errors import ApiAuthError
    from app.auth.scopes import check_permission

    with pytest.raises(ApiAuthError) as raised:
        check_permission(Request({"type": "http"}), "read")
    assert raised.value.status_code == 401
