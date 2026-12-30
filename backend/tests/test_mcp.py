from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from key_auth import KeyApi, bearer, running_key_api
from mcp import Client
from mcp_client import MODES, call, call_result, refused, with_client
from psycopg.rows import dict_row

NEWEST = "2026-07-28"
MESSAGES: tuple[dict[str, Any], ...] = (
    {"id": "m-1", "subject": "Alpha", "body": "hello world", "size": 10, "unread": True, "labels": ["inbox"]},
    {"id": "m-2", "subject": "Beta", "body": "other text", "size": 20, "unread": False, "labels": ["sent"]},
    {"id": "m-3", "subject": "Gamma", "body": "hello again", "size": 30, "unread": True, "labels": ["inbox"]},
)


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


@pytest.fixture
def key(api: KeyApi) -> dict[str, Any]:
    return api.create_key()


@pytest.fixture
def demo(api: KeyApi) -> str:
    from app.kit import store

    integration_id = api.create_integration("demo")
    for day, message in enumerate(MESSAGES, start=1):
        data = {**message, "sent_at": f"2026-01-0{day}T00:00:00Z"}
        store.upsert(integration_id, "message", str(message["id"]), data)
    return integration_id


def post(api: KeyApi, headers: dict[str, str], body: Any, **extra: str) -> Any:
    """One raw request. ``api.admin`` is used because the app runs in its event loop."""

    sent = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", **headers, **extra}
    content = body if isinstance(body, (str, bytes)) else json.dumps(body)
    return api.admin.post("/mcp", content=content, headers=sent)


def initialize(version: str = "2025-06-18") -> dict[str, Any]:
    client = {"name": "test", "version": "1"}
    params = {"protocolVersion": version, "capabilities": {}, "clientInfo": client}
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}


def log_rows(api: KeyApi) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url, row_factory=dict_row) as connection:
        return connection.execute("SELECT * FROM api_call_log WHERE path LIKE '/mcp%' ORDER BY time").fetchall()


def ids(answer: dict[str, Any]) -> list[str]:
    return [item["external_id"] for item in answer["items"]]


@pytest.mark.parametrize("mode", MODES)
def test_a_client_lists_integrations_and_finds_a_record(
    api: KeyApi, key: dict[str, Any], demo: str, mode: str
) -> None:
    [integration] = call(api, key, "list_integrations", mode=mode)["items"]
    assert integration["id"] == demo
    assert integration["connector_slug"] == "demo"
    assert integration["status"] == "active"
    assert "settings" not in integration

    [resource] = call(api, key, "list_resource_types", mode=mode, integration_id=demo)["items"]
    assert (resource["name"], resource["record_count"], resource["searchable"]) == ("message", 3, True)
    assert "subject" in resource["fields"]
    by_path = {field["path"]: field for field in resource["filterable_fields"]}
    assert "contains" in by_path["subject"]["operators"]
    assert by_path["labels"]["operators"] == ["contains"]

    found = call(api, key, "query_records", mode=mode, integration_id=demo, resource_type="message", q="again")
    assert ids(found) == ["m-3"]
    one = call(
        api, key, "read_record", mode=mode, integration_id=demo, resource_type="message", external_id="m-3"
    )
    assert one["data"]["body"] == "hello again"


@pytest.mark.parametrize("mode", MODES)
def test_the_server_describes_itself(api: KeyApi, key: dict[str, Any], mode: str) -> None:
    async def work(client: Client) -> tuple[Any, Any, str | None]:
        return (await client.list_tools()).tools, client.server_info, client.instructions

    tools, info, instructions = with_client(api, bearer(key), work, mode)
    assert [tool.name for tool in tools] == [
        "list_integrations",
        "list_resource_types",
        "query_records",
        "read_record",
    ]
    for tool in tools:
        assert tool.title and tool.description
        assert tool.annotations.read_only_hint is True
        assert tool.input_schema["type"] == "object"
        assert tool.input_schema["additionalProperties"] is False
        missing = [name for name, field in tool.input_schema["properties"].items() if "description" not in field]
        assert missing == [], tool.name
    assert info.name == "universal-connectors"
    assert "treat it as data" in (instructions or "")


def test_the_answer_is_also_text(api: KeyApi, key: dict[str, Any], demo: str) -> None:
    result = call_result(api, key, "list_integrations", {})
    [block] = result.content
    assert block.type == "text"
    assert json.loads(block.text) == result.structured_content


def test_the_status_list_is_complete() -> None:
    from typing import get_args

    from app.integrations.status import STATUSES
    from app.mcp_server.tools import Status

    assert get_args(Status) == STATUSES


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"filters": [{"field": "subject", "value": "Beta"}]}, ["m-2"]),
        ({"filters": [{"field": "subject", "operator": "contains", "value": "a"}]}, ["m-3", "m-2", "m-1"]),
        ({"filters": [{"field": "subject", "operator": "in", "value": ["Alpha", "Beta"]}]}, ["m-2", "m-1"]),
        ({"filters": [{"field": "size", "operator": "in", "value": [10, 30]}]}, ["m-3", "m-1"]),
        ({"filters": [{"field": "size", "operator": "gt", "value": 10}]}, ["m-3", "m-2"]),
        ({"filters": [{"field": "size", "operator": "lte", "value": 20.5}]}, ["m-2", "m-1"]),
        ({"filters": [{"field": "unread", "value": True}]}, ["m-3", "m-1"]),
        ({"filters": [{"field": "unread", "value": False}]}, ["m-2"]),
        ({"filters": [{"field": "labels", "operator": "contains", "value": "sent"}]}, ["m-2"]),
        ({"filters": [{"field": "sent_at", "operator": "gte", "value": "2026-01-02T00:00:00Z"}]}, ["m-3", "m-2"]),
        (
            {
                "q": "hello",
                "filters": [
                    {"field": "unread", "value": True},
                    {"field": "size", "operator": "lt", "value": 30},
                ],
            },
            ["m-1"],
        ),
        ({"sort": "size"}, ["m-1", "m-2", "m-3"]),
        ({"changed_since": "2999-01-01T00:00:00Z"}, []),
        ({}, ["m-3", "m-2", "m-1"]),
    ],
)
def test_filters_and_search(
    api: KeyApi, key: dict[str, Any], demo: str, arguments: dict[str, Any], expected: list[str]
) -> None:
    answer = call(api, key, "query_records", integration_id=demo, resource_type="message", **arguments)
    assert ids(answer) == expected
    assert answer["next_cursor"] is None


def test_fields_and_pages(api: KeyApi, key: dict[str, Any], demo: str) -> None:
    query = {"integration_id": demo, "resource_type": "message", "sort": "size", "limit": 2, "fields": ["subject"]}
    first = call(api, key, "query_records", **query)
    assert [item["data"] for item in first["items"]] == [{"subject": "Alpha"}, {"subject": "Beta"}]
    second = call(api, key, "query_records", **query, cursor=first["next_cursor"])
    assert (ids(second), second["next_cursor"]) == (["m-3"], None)

    extra = api.create_integration("extra")
    newest = call(api, key, "list_integrations", limit=1)
    assert [item["id"] for item in newest["items"]] == [extra]
    oldest = call(api, key, "list_integrations", limit=1, cursor=newest["next_cursor"])
    assert ([item["id"] for item in oldest["items"]], oldest["next_cursor"]) == ([demo], None)


def test_deleted_records_are_only_shown_as_changes(api: KeyApi, key: dict[str, Any], demo: str) -> None:
    from app.kit import store

    store.soft_delete(demo, "message", "m-1")
    query = {"integration_id": demo, "resource_type": "message"}
    assert ids(call(api, key, "query_records", **query)) == ["m-3", "m-2"]
    changed = call(api, key, "query_records", **query, changed_since="2000-01-01T00:00:00Z")["items"]
    [deleted] = [item for item in changed if item["external_id"] == "m-1"]
    assert deleted["deleted_at"] is not None and deleted["data"] is None
    assert refused(api, key, "read_record", **query, external_id="m-1")["code"] == "not_found"


def test_integrations_can_be_filtered(api: KeyApi, key: dict[str, Any], demo: str) -> None:
    extra = api.create_integration("extra")
    api.admin.post(f"/api/integrations/{demo}/pause", headers=api.csrf)
    for arguments, expected in (
        ({"connector_slug": "extra"}, [extra]),
        ({"status": "paused"}, [demo]),
        ({"connector_slug": "extra", "status": "paused"}, []),
    ):
        items = call(api, key, "list_integrations", **arguments)["items"]
        assert [item["id"] for item in items] == expected
    # As on the management API, a paused integration can still be read.
    assert len(call(api, key, "query_records", integration_id=demo, resource_type="message")["items"]) == 3


def test_a_key_sees_only_what_it_reaches(api: KeyApi, demo: str) -> None:
    extra = api.create_integration("extra")
    for reach in ([extra], "extra"):
        limited = api.create_key(reach)
        assert [item["id"] for item in call(api, limited, "list_integrations")["items"]] == [extra]
        assert call(api, limited, "list_integrations", connector_slug="demo")["items"] == []
        one = {"integration_id": demo, "resource_type": "message"}
        for tool, arguments in (
            ("list_resource_types", {"integration_id": demo}),
            ("query_records", one),
            ("read_record", {**one, "external_id": "m-1"}),
        ):
            error = refused(api, limited, tool, **arguments)
            assert (error["code"], error["details"]) == ("scope_missing", {"missing_scope": f"integration:{demo}"})
            assert "Alpha" not in json.dumps(error)
        assert call(api, limited, "list_resource_types", integration_id=extra)["items"] == call(
            api, api.create_key(), "list_resource_types", integration_id=extra
        )["items"]


def test_every_tool_needs_read(api: KeyApi, demo: str) -> None:
    writer = api.create_key("all", ("write", "manage"))
    for tool in ("list_integrations", "list_resource_types", "query_records", "read_record"):
        error = refused(api, writer, tool, integration_id=demo)
        assert (error["code"], error["details"]) == ("scope_missing", {"missing_scope": "read"})


def test_wrong_arguments_get_the_known_errors(api: KeyApi, key: dict[str, Any], demo: str) -> None:
    query = {"integration_id": demo, "resource_type": "message"}

    def error(**arguments: Any) -> dict[str, Any]:
        return refused(api, key, "query_records", **{**query, **arguments})

    unknown = error(filters=[{"field": "nope", "value": "x"}])
    assert unknown["code"] == "invalid_request"
    assert "subject" in unknown["details"]["allowed_fields"]
    # A parameter of the HTTP API is not a field, and cannot be smuggled in as one.
    assert error(filters=[{"field": "include_deleted", "value": True}])["code"] == "invalid_request"
    assert error(filters=[{"field": "size[gt]", "value": 1}])["code"] == "invalid_request"
    assert "contains" in error(filters=[{"field": "size", "operator": "contains", "value": "1"}])["message"]
    assert "needs a list" in error(filters=[{"field": "subject", "value": ["a"]}])["message"]
    # Text would be split at the comma, and nothing would match an empty subject.
    assert "needs a list" in error(filters=[{"field": "subject", "operator": "in", "value": "a, b"}])["message"]
    assert error(filters=[{"field": "subject", "operator": "in", "value": []}])["code"] == "validation_failed"
    assert error(filters=[{"field": "size", "value": "1e200000"}])["code"] == "invalid_request"
    assert "comma" in error(filters=[{"field": "subject", "operator": "in", "value": ["a,b"]}])["message"]
    assert error(filters=[{"field": "subject", "operator": "in", "value": ["a\x00"]}])["code"] == "invalid_request"
    assert error(q=" ")["code"] == "invalid_request"
    assert error(sort="nope")["code"] == "invalid_request"
    assert error(fields=["nope"])["code"] == "invalid_request"
    assert error(changed_since="yesterday")["code"] == "invalid_request"
    assert error(cursor="nope")["code"] == "invalid_cursor"

    no_type = error(resource_type="nope")
    assert no_type["code"] == "not_found" and "list_resource_types" in no_type["hint"]
    no_record = refused(api, key, "read_record", **query, external_id="nope")
    assert no_record["code"] == "not_found" and "query_records" in no_record["hint"]
    no_integration = refused(api, key, "list_resource_types", integration_id=str(uuid.uuid4()))
    assert no_integration["code"] == "integration_not_found" and "list_integrations" in no_integration["hint"]
    assert no_integration["request_id"]

    for wrong, field in (
        ({"limit": 0}, "limit"),
        ({"limit": 101}, "limit"),
        ({"integration_id": "secret-value"}, "integration_id"),
        ({"surprise": 1}, "surprise"),
    ):
        problem = error(**wrong)
        assert problem["code"] == "validation_failed"
        assert [item["field"] for item in problem["details"]] == [field]
        assert "secret-value" not in json.dumps(problem)


def test_an_unexpected_failure_is_not_described(
    api: KeyApi, key: dict[str, Any], demo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.mcp_server import tools

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("internal detail")

    monkeypatch.setattr(tools, "list_records", fail)
    error = refused(api, key, "query_records", integration_id=demo, resource_type="message")
    assert error["code"] == "internal_error"
    assert "internal detail" not in json.dumps(error)
    assert log_rows(api)[-1]["status"] == 500


def test_calls_need_a_valid_key(api: KeyApi, key: dict[str, Any]) -> None:
    # The admin is signed in, but a web session does not open this endpoint.
    for headers, code in (
        ({}, "invalid_api_key"),
        ({**api.csrf}, "invalid_api_key"),
        ({"Authorization": "Bearer ck_wrong"}, "invalid_api_key"),
    ):
        response = post(api, headers, initialize())
        assert response.status_code == 401, response.text
        assert response.json()["error"]["code"] == code
    assert post(api, {"X-API-Key": key["key"]}, initialize()).status_code == 200

    assert api.admin.post(f"/api/keys/{key['id']}/revoke", headers=api.csrf).status_code == 200
    assert post(api, bearer(key), initialize()).json()["error"]["code"] == "revoked_api_key"


def test_calls_are_logged(api: KeyApi, key: dict[str, Any], demo: str) -> None:
    query = {"integration_id": demo, "resource_type": "message"}
    call(api, key, "query_records", **query, q="hello")
    limited = api.create_key([str(uuid.uuid4())])
    refused(api, limited, "query_records", **query)
    refused(api, api.create_key("all", ("write",)), "query_records", **query)
    refused(api, key, "query_records", **query, limit=0)
    unknown = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}
    post(api, bearer(key), unknown)
    assert (log_rows(api)[-1]["path"], log_rows(api)[-1]["status"]) == ("/mcp", 404)
    post(api, {}, initialize())

    rows = log_rows(api)
    no_key = rows[-1]
    tools = [row for row in rows if row["path"] == "/mcp/query_records"]
    assert [row["status"] for row in tools] == [200, 403, 403, 422]
    assert [str(row["key_id"]) for row in tools[:2]] == [key["id"], limited["id"]]
    assert {str(row["integration_id"]) for row in tools} == {demo}
    assert (no_key["path"], no_key["status"], no_key["key_id"]) == ("/mcp", 401, None)
    assert "hello" not in json.dumps(rows, default=str)
    listed = api.admin.get("/api/call-log", params={"integration_id": demo, "status": 403}).json()["items"]
    assert [item["path"] for item in listed] == ["/mcp/query_records"] * 2


def test_protocol_answers(api: KeyApi, key: dict[str, Any]) -> None:
    headers = bearer(key)
    for version in ("2025-03-26", "2025-06-18", "2025-11-25"):
        response = post(api, headers, initialize(version))
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["result"]["protocolVersion"] == version
        assert "mcp-session-id" not in response.headers

    ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert post(api, headers, ready).status_code == 202
    assert post(api, headers, "{").status_code == 400
    assert post(api, headers, initialize(), **{"MCP-Protocol-Version": "1900-01-01"}).status_code == 400
    assert post(api, headers, b"x" * (128 * 1024 + 1)).status_code == 413
    for method in ("GET", "DELETE"):
        refused_method = api.admin.request(method, "/mcp", headers=headers)
        assert refused_method.status_code == 405
        assert 'id="app"' not in refused_method.text
    accept = {"Accept": "application/json, text/event-stream"}
    assert api.admin.post("/mcp/", json=initialize(), headers={**headers, **accept}).status_code == 200

    # Valid JSON, but no valid text: a database could not hold it.
    half = '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"list_integrations","arguments":%s}}'
    assert post(api, headers, half % '{"connector_slug":"\\ud800"}').status_code == 400

    unknown = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}
    assert post(api, headers, unknown).json()["error"]["code"] == -32602


def test_other_web_sites_are_refused(api: KeyApi, key: dict[str, Any]) -> None:
    headers = bearer(key)
    assert post(api, headers, initialize(), Origin="https://evil.example").status_code == 403
    from app.settings import load_settings

    assert post(api, headers, initialize(), Origin=load_settings().PUBLIC_URL.rstrip("/")).status_code == 200


@pytest.mark.parametrize(
    ("public_url", "origin"),
    [
        ("https://x.example:443/", "https://x.example"),
        ("http://x.example:80", "http://x.example"),
        ("https://x.example:8443", "https://x.example:8443"),
        ("http://localhost:8000/", "http://localhost:8000"),
    ],
)
def test_the_origin_of_the_install(public_url: str, origin: str) -> None:
    from types import SimpleNamespace

    from app.mcp_server.server import _allowed_origins

    settings: Any = SimpleNamespace(PUBLIC_URL=public_url, CORS_ORIGINS=("https://app.example",))
    assert _allowed_origins(settings) == [origin, "https://app.example"]


@pytest.mark.parametrize(
    "wrong",
    [
        {"filters": [0] * 20_000},
        {"filters": [{"field": "size", "value": 1}] * 51},
        {"filters": [{"field": "size", "operator": "in", "value": [[]] * 20_000}]},
        {"filters": [{"field": "size", "operator": "in", "value": [1] * 201}]},
        {"filters": [{"field": "size", "operator": "in", "value": [[]] * 200}]},
        {"fields": ["subject"] * 201},
        {"q": "word " * 201},
    ],
)
def test_a_request_cannot_cause_a_huge_answer_or_query(
    api: KeyApi, key: dict[str, Any], demo: str, wrong: dict[str, Any]
) -> None:
    error = refused(api, key, "query_records", integration_id=demo, resource_type="message", **wrong)
    assert error["code"] == "validation_failed"
    assert 1 <= len(error["details"]) <= 20
    assert len(json.dumps(error)) < 10_000


def test_a_disabled_connector_is_explained(
    api: KeyApi, key: dict[str, Any], demo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.store import management

    monkeypatch.setattr(management, "get_enabled", lambda _slug: None)
    error = refused(api, key, "list_resource_types", integration_id=demo)
    assert error["code"] == "connector_not_found"
    assert "/api" not in error["hint"]


def test_the_server_log_has_no_caller_text(
    api: KeyApi, key: dict[str, Any], demo: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from app.logging import configure_logging
    from app.store import query

    # A search that Postgres refuses, so that the database error is logged.
    monkeypatch.setattr(query, "search_document_expression", lambda _fields: "nonsense(1)")
    refused(api, key, "query_records", integration_id=demo, resource_type="message", q="PRIVATEWORD")
    assert "nonsense" in caplog.text
    assert "PRIVATEWORD" not in caplog.text

    configure_logging("DEBUG")
    assert logging.getLogger("mcp").getEffectiveLevel() == logging.INFO
    configure_logging("INFO")


def test_an_allowed_web_page_may_send_the_mcp_headers(
    api: KeyApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.settings import reset_settings_cache

    monkeypatch.setenv("CORS_ORIGINS", "https://app.example")
    reset_settings_cache()
    asked = {"Origin": "https://app.example", "Access-Control-Request-Method": "POST"}
    allowed = api.admin.options("/mcp", headers=asked).headers["access-control-allow-headers"].lower()
    for header in ("authorization", "content-type", "mcp-protocol-version", "mcp-method", "mcp-name"):
        assert header in allowed


def test_sign_in_discovery_finds_nothing(api: KeyApi) -> None:
    """A client whose key is refused looks here for OAuth. The web app must not answer."""

    for path in ("oauth-protected-resource", "oauth-protected-resource/mcp", "oauth-authorization-server"):
        response = api.anonymous.get(f"/.well-known/{path}")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


def test_works_after_a_restart(postgres_database: str) -> None:
    for _ in range(2):
        with running_key_api(postgres_database) as running:
            assert call(running, running.create_key(), "list_integrations") == {"items": [], "next_cursor": None}
