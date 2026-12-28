from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api
from openapi_quality import documentation_gaps, missing_error_codes, operations, raised_codes, schema_problems
from openapi_spec_validator import OpenAPIV31SpecValidator
from pydantic import BaseModel, Field

from app.endpoint_docs import endpoint_docs

# Catch-all routes that only refuse unknown paths.
FALLBACKS = {"unknown_api_path", "connector_endpoint"}
PUBLIC_PATH = re.compile(r"^/api/|^/[^/]+-integration/")
# The Gmail docs ticket documents these. Only these operations are let through, and only
# until they are complete: test_complete then fails until the entry is removed.
NOT_DOCUMENTED_YET = {
    "GET /gmail-integration/{integration_id}/account",
    "GET /gmail-integration/{integration_id}/records/{resource}",
    "GET /gmail-integration/{integration_id}/records/{resource}/{external_id}",
}


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    """The app with every connector it ships, and the test connectors."""

    from app.connectors import registry
    from app.connectors.mount import mount_connector_routers
    from app.main import app

    shipped = list(registry.CONNECTORS)
    with running_key_api(postgres_database) as running:
        registry.load_registry([*shipped, *registry.CONNECTORS, "fakes.connectors.oauthdemo"])
        mount_connector_routers(app)
        yield running


@pytest.fixture
def document(api: KeyApi) -> dict[str, Any]:
    response = api.anonymous.get("/openapi.json")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _public_routes(app: FastAPI) -> set[str]:
    """Read the routes themselves, so that one hidden from the document is noticed."""

    found: set[str] = set()
    for route in iter_route_contexts(app.routes):
        path = route.path_format
        if isinstance(route.original_route, APIRoute) and path and PUBLIC_PATH.match(path):
            if route.name not in FALLBACKS:
                found |= {f"{method} {path}" for method in route.methods or ()}
    return found


def test_covers_all_routes(api: KeyApi, document: dict[str, Any]) -> None:
    from app.main import app

    documented = {name for name, _ in operations(document)}
    assert _public_routes(app) - documented == set()
    assert {
        "GET /api/integrations",
        "POST /demo-integration/{integration_id}/send",
        "GET /demo-integration/{integration_id}/records/{resource}",
        "GET /demo-integration/{integration_id}/records/{resource}/{external_id}",
    } <= documented

    assert document["openapi"].startswith("3.1.")
    assert [error.message for error in OpenAPIV31SpecValidator(document).iter_errors()] == []

    for page, assets in (
        ("/docs", {"swagger-ui-bundle.js", "swagger-ui.css"}),
        ("/redoc", {"redoc.standalone.js"}),
    ):
        opened = api.anonymous.get(page)
        assert opened.status_code == 200
        assert "/openapi.json" in opened.text
        assert not re.search(r"""(?:src|href)=["'](?:https?:)?//""", opened.text), f"{page} needs another host"
        assert set(re.findall(r"/docs/assets/([\w.-]+)", opened.text)) == assets
        for asset in assets:
            assert len(api.anonymous.get(f"/docs/assets/{asset}").content) > 10_000
    assert api.anonymous.get("/docs/assets/none.js").status_code == 404


def test_complete(document: dict[str, Any]) -> None:
    from app.main import app
    from app.openapi import documented_routes

    gaps = documentation_gaps(document)
    for route in documented_routes(app):
        for method in route.methods or ():
            operation = document["paths"][route.path_format][method.lower()]
            gaps += [
                f"{method} {route.path_format}: the error code {code} is not listed"
                for code in missing_error_codes(route, operation)
            ]
    # A gap reads "METHOD /path: what is missing".
    unexpected = [gap for gap in gaps if gap.split(": ", 1)[0] not in NOT_DOCUMENTED_YET]
    assert unexpected == [], "\n".join(unexpected)
    complete = NOT_DOCUMENTED_YET - {gap.split(": ", 1)[0] for gap in gaps}
    assert complete == set(), f"now documented, so remove from NOT_DOCUMENTED_YET: {sorted(complete)}"


class _Widget(BaseModel):
    size: int = Field(description="The size.", examples=[1])
    colour: str


def _raises_conflict() -> None:
    from app.errors import ApiError

    raise ApiError("conflict")


def _rate_limited_dependency() -> None:
    from app.errors import ApiError

    raise ApiError("rate_limited")


def test_catches_gap() -> None:
    from app.auth.scopes import require_permission
    from app.openapi import build_openapi, documented_routes

    app = FastAPI()
    router = APIRouter(dependencies=[Depends(require_permission("read"))])

    @router.get(
        "/api/widgets",
        dependencies=[Depends(_rate_limited_dependency)],
        **endpoint_docs(summary="Read", what="Reads.", when="Always.", side_effects="None.", response=_Widget),
    )
    def widgets() -> None:
        _raises_conflict()

    app.include_router(router)
    document = build_openapi(app)
    gaps = documentation_gaps(document)

    assert any("GET /api/widgets" in gap and "colour" in gap and "description" in gap for gap in gaps), gaps
    assert any("GET /api/widgets" in gap and "colour" in gap and "example" in gap for gap in gaps), gaps
    assert not any("size" in gap for gap in gaps), gaps
    [route] = documented_routes(app)
    assert missing_error_codes(route, document["paths"]["/api/widgets"]["get"]) == ["conflict", "rate_limited"]


def test_access_and_idempotency_come_from_the_dependencies(document: dict[str, Any]) -> None:
    def described(method: str, path: str) -> tuple[str, dict[str, Any]]:
        operation = document["paths"][path][method]
        return operation["description"], operation

    text, send = described("post", "/demo-integration/{integration_id}/send")
    assert "`write` permission" in text
    assert "Accepts `Idempotency-Key`" in text
    assert "Idempotency-Key" in {item["name"] for item in send["parameters"]}
    assert {"idempotency_key_reused", "integration_paused"} <= set(send["responses"]["409"]["content"]["application/json"]["examples"])
    assert send["security"] == [{"bearerKey": []}, {"headerKey": []}]

    text, _ = described("post", "/api/integrations/{integration_id}/pause")
    assert "`manage` permission" in text
    text, _ = described("get", "/api/call-log")
    assert "`read` permission and the `integrations` scope `all`" in text
    text, create_key = described("post", "/api/keys")
    assert "Refuses `Idempotency-Key`" in text
    assert "An API key is refused" in text
    assert create_key["security"] == [{"session": [], "csrf": []}]
    assert described("get", "/api/health")[1]["security"] == []


def test_records_use_the_schema_of_the_connector(document: dict[str, Any]) -> None:
    listing = document["paths"]["/demo-integration/{integration_id}/records/{resource}"]["get"]
    parameters = {item["name"]: item for item in listing["parameters"]}
    assert parameters["resource"]["schema"]["enum"] == ["message"]
    assert {"subject", "size", "unread", "sent_at", "labels[contains]", "q", "sort", "changed_since"} <= set(parameters)
    assert "`size[gte]`" in parameters["size"]["description"]
    assert "-size" in parameters["sort"]["schema"]["enum"]
    assert "labels" not in parameters["sort"]["schema"]["enum"]
    [example] = listing["responses"]["200"]["content"]["application/json"]["examples"].values()
    assert example["value"]["items"][0]["data"]["subject"] == "Invoice 42"

    # No resource of this connector can be filtered or searched.
    plain = document["paths"]["/extra-integration/{integration_id}/records/{resource}"]["get"]
    assert "q" not in {item["name"] for item in plain["parameters"]}


def test_real_answers_fit_the_document(api: KeyApi, document: dict[str, Any]) -> None:
    """The response schemas are written beside the handlers, so compare them with real answers."""

    from app.kit import store

    client: TestClient = api.anonymous
    key = bearer(api.create_key("all", ("read", "write", "manage")))
    integration = api.create_integration("demo")
    store.upsert(integration, "message", "m-1", {"id": "m-1", "subject": "Hello", "size": 3, "labels": ["inbox"]})
    key_id = api.create_key()["id"]
    one = {"integration_id": integration, "slug": "demo", "resource": "message", "external_id": "m-1"}
    records = "/demo-integration/{integration_id}/records/{resource}"
    managed = "/api/integrations/{integration_id}/records/{resource}"
    calls: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", "/api/health", {}),
        ("GET", "/api/connectors", {}),
        ("GET", "/api/connectors/{slug}", {}),
        ("POST", "/api/integrations", {"json": {"connector_slug": "demo", "settings": DEMO_SETTINGS}}),
        ("POST", "/api/integrations", {"json": {"connector_slug": "demo", "draft": True}}),
        ("GET", "/api/integrations", {}),
        ("GET", "/api/integrations/{integration_id}", {}),
        ("PATCH", "/api/integrations/{integration_id}", {"json": {"name": "New"}}),
        ("POST", "/api/integrations/{integration_id}/test", {}),
        ("POST", "/api/integrations/{integration_id}/connect", {}),
        ("GET", records, {"params": {"subject": "Hello", "size[gte]": 1, "labels[contains]": "inbox", "sort": "-size", "q": "hello"}}),
        ("GET", records, {"params": {"changed_since": "2026-01-01T00:00:00Z", "fields": "subject"}}),
        ("GET", records + "/{external_id}", {}),
        ("GET", "/api/integrations/{integration_id}/resources", {}),
        ("GET", managed, {"params": {"subject[contains]": "Hel", "sort": "-size", "fields": "id,subject"}}),
        ("GET", managed + "/{external_id}", {}),
        ("GET", "/demo-integration/{integration_id}/ping", {}),
        ("POST", "/demo-integration/{integration_id}/send", {"json": {"to": "jane@example.com"}}),
        ("POST", "/api/integrations/{integration_id}/pause", {}),
        ("GET", records, {}),  # refused, because it is paused
        ("POST", "/api/integrations/{integration_id}/resume", {}),
        (
            "POST",
            "/api/integrations/{integration_id}/sync",
            {"json": {"resource": "message", "mode": "incremental"}},
        ),
        ("GET", "/api/integrations/{integration_id}/sync-runs", {}),
        ("DELETE", "/api/integrations/{integration_id}", {}),
        ("GET", "/api/call-log", {}),
    ]
    answers = [
        (method, path, client.request(method, path.format(**one), headers=key, **options))
        for method, path, options in calls
    ]
    by_session: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", "/api/auth/session", {}),
        ("GET", "/api/keys", {}),
        ("GET", "/api/keys/{key_id}", {}),
        (
            "POST",
            "/api/keys",
            {"json": {"name": "k", "scopes": {"integrations": [integration], "permissions": ["read"]}}},
        ),
        ("POST", "/api/keys/{key_id}/rotate", {"json": {"grace_days": 1}}),
        ("POST", "/api/keys/{key_id}/revoke", {}),
        ("POST", "/api/auth/sign-out", {}),
        ("GET", "/api/auth/session", {}),
    ]
    answers += [
        (method, path, api.admin.request(method, path.format(key_id=key_id), headers=api.csrf, **options))
        for method, path, options in by_session
    ]

    problems: list[str] = []
    for method, path, answer in answers:
        responses = document["paths"][path][method.lower()]["responses"]
        documented = responses.get(str(answer.status_code))
        if documented is None:
            problems.append(f"{method} {path}: {answer.status_code} is not documented: {answer.text}")
            continue
        content = documented["content"]["application/json"]
        problems += [
            f"{method} {path}: {problem}" for problem in schema_problems(content["schema"], answer.json(), document)
        ]
        if answer.status_code >= 400 and answer.json()["error"]["code"] not in content["examples"]:
            problems.append(f"{method} {path}: {answer.json()['error']['code']} is not documented")
    assert problems == [], "\n".join(problems)
    assert sum(answer.status_code >= 400 for *_, answer in answers) == 1


def test_raised_codes_follow_calls_and_caught_errors() -> None:
    from app.integrations.status import pause_integration
    from app.oauth import finish_callback

    assert {"conflict", "integration_not_found"} <= raised_codes(pause_integration)
    # The callback turns errors of the token exchange into a page.
    assert raised_codes(finish_callback) == {"invalid_request"}


def test_unknown_error_code_is_refused() -> None:
    with pytest.raises(ValueError, match="no_such_code"):
        endpoint_docs(summary="x", what="x", when="x", side_effects="x", errors={"no_such_code": "x"})
