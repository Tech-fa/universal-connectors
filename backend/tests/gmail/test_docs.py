from __future__ import annotations

import base64
import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, running_key_api
from openapi_quality import documentation_gaps, missing_error_codes, operations

from conftest import admin_environ, reset_database
from gmail.test_backfill import make_message
from gmail.test_write import EMAIL, _ready

SENDING = {
    "POST /gmail-integration/{integration_id}/messages/send",
    "POST /gmail-integration/{integration_id}/messages/{message_id}/reply",
    "POST /gmail-integration/{integration_id}/messages/{message_id}/reply-all",
    "POST /gmail-integration/{integration_id}/messages/{message_id}/forward",
    "POST /gmail-integration/{integration_id}/drafts/{draft_id}/send",
}
WARNING = "This sends a real email."
WORKFLOW_NAMES = (
    "Find unread mail",
    "Read a thread",
    "Reply",
    "Send with an attachment",
    "Label and archive",
)


@pytest.fixture
def google() -> Iterator[Any]:
    from fakes.google import FakeGoogle

    running = FakeGoogle().start()
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def api(postgres_database: str, google: Any) -> Iterator[KeyApi]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)

    from app.connectors import gmail, registry
    from app.connectors.gmail.client import configure_limiter, reset_limiter
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    gmail.point_at(google.base_url)
    reset_limiter()
    configure_limiter(limit=10_000_000, window_seconds=60, sleeper=lambda _seconds: None)
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["app.connectors.gmail"]
    try:
        with TestClient(app) as admin:
            yield KeyApi(admin, TestClient(app), postgres_database)
    finally:
        reset_limiter()
        registry.CONNECTORS[:] = original
        registry.load_registry()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture
def docs_api(postgres_database: str) -> Iterator[KeyApi]:
    """The app with the shipped Gmail connector, so its routes are in the document."""

    from app.connectors import registry
    from app.connectors.mount import mount_connector_routers
    from app.main import app

    shipped = list(registry.CONNECTORS)
    with running_key_api(postgres_database) as running:
        registry.load_registry(shipped)
        mount_connector_routers(app)
        yield running


def _gmail_gaps(document: dict[str, Any], app: Any) -> list[str]:
    from app.openapi import documented_routes

    gaps = [gap for gap in documentation_gaps(document) if "/gmail-integration/" in gap.split(": ", 1)[0]]
    for route in documented_routes(app):
        if "/gmail-integration/" not in str(route.path_format):
            continue
        for method in route.methods or ():
            operation = document["paths"][route.path_format][method.lower()]
            gaps += [
                f"{method} {route.path_format}: the error code {code} is not listed"
                for code in missing_error_codes(route, operation)
            ]
    return gaps


def test_complete(docs_api: KeyApi) -> None:
    from app.main import app

    document = docs_api.anonymous.get("/openapi.json").json()
    gmail_ops = {name for name, _operation in operations(document) if "/gmail-integration/" in name}
    assert gmail_ops, "the document lists no Gmail operations"
    assert "GET /gmail-integration/{integration_id}/account" in gmail_ops

    gaps = _gmail_gaps(document, app)
    assert gaps == [], "\n".join(gaps)

    missing_warning = []
    for name in sorted(SENDING):
        method, path = name.split(" ", 1)
        description = str(document["paths"][path][method.lower()].get("description") or "")
        if not description.startswith(WARNING):
            missing_warning.append(name)
    assert missing_warning == [], f"sending calls without the warning: {missing_warning}"


def _operations_by_id(document: dict[str, Any]) -> dict[str, tuple[str, str, dict[str, Any]]]:
    found: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for name, operation in operations(document):
        operation_id = operation.get("operationId")
        if isinstance(operation_id, str) and operation_id:
            method, path = name.split(" ", 1)
            found[operation_id] = (method, path, operation)
    return found


def _fill(path: str, context: dict[str, str]) -> str:
    filled = path
    for key, value in context.items():
        filled = filled.replace("{" + key + "}", value)
    return filled


def _remember(context: dict[str, str], path: str, payload: Any) -> None:
    if not isinstance(payload, dict):
        return
    if path == "/api/integrations":
        for item in payload.get("items") or []:
            if item.get("connector_slug") == "gmail" and item.get("status") == "active":
                context["integration_id"] = str(item["id"])
                return
        raise AssertionError("no active Gmail integration in the list")
    if path.endswith("/messages") and "items" in payload:
        items = payload.get("items") or []
        assert items, "the message list was empty"
        first = items[0]
        context["message_id"] = str(first["id"])
        context["thread_id"] = str(first["threadId"])
        return
    if path.endswith("/labels") and payload.get("id"):
        context["label_id"] = str(payload["id"])
        return
    if "/threads/" in path and payload.get("id"):
        context["thread_id"] = str(payload["id"])
        messages = payload.get("messages") or []
        if messages:
            context["message_id"] = str(messages[0]["id"])


def _body(operation_id: str, context: dict[str, str]) -> dict[str, Any] | None:
    if operation_id.endswith("messages_send_post"):
        return {
            "to": ["alan@example.com"],
            "subject": "Workflow file",
            "text": "See the attached note.",
            "attachments": [
                {
                    "filename": "notes.txt",
                    "mime_type": "text/plain",
                    "content": base64.b64encode(b"hello file").decode("ascii"),
                }
            ],
        }
    if operation_id.endswith("reply_post"):
        return {"text": "Thanks."}
    if operation_id.endswith("labels_post"):
        return {"name": "Follow up"}
    if operation_id.endswith("modify_post"):
        return {"add_label_ids": [context["label_id"]], "remove_label_ids": []}
    return None


def _params(operation_id: str, instruction: str) -> dict[str, str]:
    params: dict[str, str] = {}
    if operation_id == "list_integrations_api_integrations_get":
        params["connector"] = "gmail"
        params["status"] = "active"
    if operation_id.endswith("messages_get") and "unread=true" in instruction:
        params["unread"] = "true"
    return params


def test_workflows(api: KeyApi, google: Any) -> None:
    from app.connectors.gmail.workflows import workflows

    mailbox = [
        make_message(
            "m-keep",
            thread_id="thr-keep",
            subject="Keep this",
            sender="Ada Lovelace <ada@example.com>",
            to=f"Write User <{EMAIL}>",
            labels=["INBOX", "UNREAD"],
            unread=True,
            body="Please read",
        )
    ]
    integration_id, headers = _ready(api, google, mailbox)
    document = api.anonymous.get("/openapi.json").json()
    by_id = _operations_by_id(document)
    guide = api.anonymous.get("/docs/agents.md")
    assert guide.status_code == 200, guide.text
    for name in WORKFLOW_NAMES:
        assert f"Gmail: {name}" in guide.text, f"the agent guide is missing workflow {name!r}"

    declared = {workflow.name: workflow for workflow in workflows}
    assert tuple(declared) == WORKFLOW_NAMES

    finished = 0
    for name in WORKFLOW_NAMES:
        workflow = declared[name]
        context = {"integration_id": integration_id}
        for index, step in enumerate(workflow.steps, start=1):
            found = by_id.get(step.operation_id)
            assert found is not None, f"{name} step {index} names unknown operation {step.operation_id}"
            method, path, operation = found
            url = _fill(path, context)
            assert "{" not in url, f"{name} step {index} still has a path parameter: {url}"
            request_headers = dict(headers)
            if any(item.get("name") == "Idempotency-Key" for item in operation.get("parameters") or []):
                request_headers["Idempotency-Key"] = f"uc72-{name}-{index}"
            response = api.anonymous.request(
                method,
                url,
                params=_params(step.operation_id, step.instruction),
                json=_body(step.operation_id, context),
                headers=request_headers,
            )
            assert response.status_code == 200, f"{name} step {index} {method} {url}: {response.text}"
            if response.headers.get("content-type", "").startswith("application/json"):
                _remember(context, path, response.json())
        finished += 1
    assert finished == 5
    for sending in ("Reply", "Send with an attachment"):
        text = declared[sending].description + " ".join(step.instruction for step in declared[sending].steps)
        assert "Idempotency-Key" in text
        assert "real email" in text.lower()
