from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import Depends
from fastapi.routing import APIRoute
from key_auth import KeyApi, running_key_api
from openapi_quality import operations
from pydantic import BaseModel, Field

from app.auth.scopes import require_permission
from app.connectors.base import Workflow, WorkflowStep
from app.endpoint_docs import endpoint_docs

GUIDE_PATHS = ("/llms.txt", "/docs/agents.md")
# FR-APIDOC-04: the sections an agent needs on one page.
SECTIONS = (
    "Authentication",
    "Concepts",
    "Finding integration ids",
    "Endpoint catalogue",
    "Workflows",
    "Errors",
    "Pagination",
    "Idempotency",
    "Limits",
)
CONCEPTS = ("connector", "integration", "record", "scope")
PROBE_PATH = "/api/agent-guide-probe"


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _guides(api: KeyApi) -> dict[str, str]:
    pages: dict[str, str] = {}
    for path in GUIDE_PATHS:
        response = api.anonymous.get(path)
        assert response.status_code == 200, response.text
        content_type = response.headers.get("content-type", "")
        assert "markdown" in content_type or content_type.startswith("text/plain"), content_type
        assert 'id="app"' not in response.text
        pages[path] = response.text
    return pages


def _path_exists(named: str, known_paths: set[str]) -> bool:
    if named in known_paths:
        return True
    if "{slug}" not in named:
        return False
    from app.connectors.registry import enabled_connectors

    return any(named.replace("{slug}", connector.slug) in known_paths for connector in enabled_connectors())


def _heading_present(text: str, title: str) -> bool:
    pattern = rf"^#{{1,3}}\s+{re.escape(title)}\s*$"
    return re.search(pattern, text, flags=re.IGNORECASE | re.MULTILINE) is not None


def test_sections(api: KeyApi) -> None:
    pages = _guides(api)
    short = pages["/llms.txt"]
    full = pages["/docs/agents.md"]

    for path, text in pages.items():
        missing = [title for title in SECTIONS if not _heading_present(text, title)]
        assert missing == [], f"{path} is missing sections: {missing}"
        lowered = text.lower()
        for concept in CONCEPTS:
            assert concept in lowered, f"{path} does not explain {concept}"
        assert "GET /api/integrations" in text
        assert "PUBLIC_URL" in text or "http://127.0.0.1:8000" in text
        assert "Demo" in text
        assert "/mcp`" in text and "query_records" in text
        assert "Authorization: Bearer" in text or "X-API-Key" in text

    document = api.anonymous.get("/openapi.json").json()
    enum = document["components"]["schemas"]["ErrorDetail"]["properties"]["code"]["enum"]
    missing_codes = [code for code in enum if f"`{code}`" not in full]
    assert missing_codes == [], f"full guide is missing error codes: {missing_codes}"

    assert "/docs/agents.md" in short
    assert "/openapi.json" in short
    assert len(full) > len(short)

    integration_id = api.create_integration("demo")
    again = _guides(api)
    for text in again.values():
        assert integration_id not in text


class _ProbeOut(BaseModel):
    ok: bool = Field(description="Always true.", examples=[True])


def _probe() -> dict[str, bool]:
    return {"ok": True}


def test_generated(api: KeyApi) -> None:
    from app.main import app

    before = api.anonymous.get("/openapi.json").json()
    guides = _guides(api)
    for name, _operation in operations(before):
        method, path = name.split(" ", 1)
        for text in guides.values():
            assert path in text, f"{name} is missing from the guide"
            assert method in text

    route = APIRoute(
        PROBE_PATH,
        _probe,
        methods=["GET"],
        dependencies=[Depends(require_permission("read"))],
        **endpoint_docs(
            summary="Probe the agent guide",
            what="A route added only to prove the guide is generated from OpenAPI.",
            when="Used by the agent guide test.",
            side_effects="None.",
            response=_ProbeOut,
        ),
    )
    insert_at = next(
        index for index, item in enumerate(app.router.routes) if getattr(item, "path", None) == "/api/{path:path}"
    )
    app.router.routes.insert(insert_at, route)
    app.openapi_schema = None
    try:
        document = api.anonymous.get("/openapi.json").json()
        assert any(path == PROBE_PATH for path in document["paths"])
        for text in _guides(api).values():
            assert PROBE_PATH in text
            assert "agent_guide_probe" in text or "Probe the agent guide" in text
    finally:
        app.router.routes[:] = [item for item in app.router.routes if item is not route]
        app.openapi_schema = None


def test_named_endpoints_exist(api: KeyApi) -> None:
    document = api.anonymous.get("/openapi.json").json()
    known_paths = set(document["paths"])
    known_ids = {operation.get("operationId") for _name, operation in operations(document)}
    known_ids.discard(None)

    for path, text in _guides(api).items():
        named_paths = {
            item.rstrip(".,;:") for item in re.findall(r"(?:GET|POST|PUT|PATCH|DELETE) (/[^\s)`]+)", text)
        }
        missing_paths = sorted(item for item in named_paths if not _path_exists(item, known_paths))
        assert missing_paths == [], f"{path} names paths that are not in OpenAPI: {missing_paths}"

        named_ids = set(re.findall(r"`([a-z][a-z0-9_]+)`", text))
        unknown = sorted(item for item in named_ids if item.endswith(("_get", "_post", "_patch", "_delete")) and item not in known_ids)
        assert unknown == [], f"{path} names operation ids that are not in OpenAPI: {unknown}"


def test_bad_workflow(api: KeyApi) -> None:
    from app.agent_guide import workflow_problems

    document: dict[str, Any] = api.anonymous.get("/openapi.json").json()
    assert workflow_problems(document) == []

    workflow = Workflow(
        name="Reply in its thread",
        steps=(WorkflowStep(operation_id="missing_reply_operation", instruction="Send the reply."),),
    )
    problems = workflow_problems(document, extra=[("demo", workflow)])
    joined = "\n".join(problems)
    assert problems, "a workflow that names a missing operation must fail"
    assert "Reply in its thread" in joined
    assert "missing_reply_operation" in joined
