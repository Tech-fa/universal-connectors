from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator
from typing import Any

import httpx
import psycopg
import pytest
from key_auth import KeyApi, bearer, running_key_api
from openapi_quality import documentation_gaps, operations
from openapi_spec_validator import OpenAPIV31SpecValidator

from conftest import FRONTEND_DIR

PUBLIC_URL = "http://127.0.0.1:8000"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# The document that the test of the API tab loads.
FRONTEND_DOCUMENT = FRONTEND_DIR / "tests" / "fixtures" / "integration-openapi.json"
FRONTEND_ID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _document(api: KeyApi, slug: str, integration_id: str) -> dict[str, Any]:
    key = bearer(api.create_key([integration_id], ("read",)))
    response = api.anonymous.get(f"/{slug}-integration/{integration_id}/openapi.json", headers=key)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _commands(document: dict[str, Any]) -> dict[str, str]:
    return {
        f"{name} {sample['label']}": sample["source"]
        for name, operation in operations(document)
        for sample in operation.get("x-codeSamples", [])
    }


def _run(api: KeyApi, command: str, key: dict[str, Any]) -> httpx.Response:
    """Send what the curl command would send."""

    # A shell joins lines that end with a backslash. shlex does not.
    words = shlex.split(command.replace("\\\n", "").replace("YOUR_API_KEY", key["key"]))
    assert words.pop(0) == "curl"
    method, url, body = "GET", "", None
    headers: dict[str, str] = {}
    while words:
        word = words.pop(0)
        if word == "-X":
            method = words.pop(0)
        elif word == "-H":
            name, value = words.pop(0).split(": ", 1)
            headers[name] = value
        elif word == "-d":
            body = words.pop(0)
        else:
            url = word
    assert url.startswith(PUBLIC_URL + "/"), command
    response: httpx.Response = api.anonymous.request(
        method, url.removeprefix(PUBLIC_URL), headers=headers, content=body
    )
    return response


def test_own_id(api: KeyApi) -> None:
    first = api.create_integration("demo")
    second = api.create_integration("demo")
    extra = api.create_integration("extra")

    for slug, own, others in (("demo", first, (second, extra)), ("demo", second, (first, extra)), ("extra", extra, (first,))):
        document = _document(api, slug, own)
        text = json.dumps(document)

        assert "{integration_id}" not in text
        assert [path for path in document["paths"] if not path.startswith(f"/{slug}-integration/{own}/")] == []
        assert not any(other in text for other in others)
        assert {name.split(".")[0] for name in document["components"]["schemas"] if "." in name} == {slug}
        assert len(document["tags"]) == 1

        # Every example that names an integration names this one.
        named = re.findall(r'"integration_id": "([^"]*)"', text)
        assert named and set(named) == {own}
        assert "7c9e6679-7425-40de-944b-e07fc1f90ae7" not in text
        for command in _commands(document).values():
            assert command.startswith("curl ") and PUBLIC_URL in command
            assert UUID.findall(command) == [own]
            assert "Bearer YOUR_API_KEY" in command

        assert [error.message for error in OpenAPIV31SpecValidator(document).iter_errors()] == []
        assert documentation_gaps(document) == []

    assert set(_document(api, "demo", first)["paths"]) == {
        f"/demo-integration/{first}/{path}"
        for path in ("ping", "send", "vault", "vault-async", "start-job", "leak", "records/{resource}", "records/{resource}/{external_id}")
    }
    # The full document is shared, so it must still have the placeholder.
    assert "/demo-integration/{integration_id}/ping" in api.anonymous.get("/openapi.json").json()["paths"]


def test_resources(api: KeyApi) -> None:
    from fakes.connectors import demo

    integration_id = api.create_integration("demo")
    document = _document(api, "demo", integration_id)
    [declared] = demo.resource_types
    [resource] = document["x-resources"]

    assert resource["name"] == declared.name
    schema = document["components"]["schemas"][resource["schema"]["$ref"].removeprefix("#/components/schemas/")]
    assert schema["properties"] == declared.schema["properties"]
    assert [(field["path"], field["type"]) for field in resource["filterable_fields"]] == [
        (field.path, field.type) for field in declared.filterable_fields
    ]
    operators = {field["path"]: field["operators"] for field in resource["filterable_fields"]}
    assert "gte" in operators["size"]
    assert operators["labels"] == ["contains"]
    assert resource["searchable_fields"] == ["subject", "body"]

    listing = document["paths"][f"/demo-integration/{integration_id}/records/{{resource}}"]["get"]
    parameters = {parameter["name"] for parameter in listing["parameters"]}
    assert {"subject", "size", "unread", "sent_at", "labels[contains]"} <= parameters
    for name in declared.schema["properties"]:
        assert f"`{name}`" in document["info"]["description"]


def test_copied_commands_work(api: KeyApi) -> None:
    from app.kit import store

    integration_id = api.create_integration("demo")
    stored = {"id": "it's 1? é", "subject": "Hello"}
    store.upsert(integration_id, "message", stored["id"], stored)
    store.upsert(integration_id, "message", "a/b", {"id": "a/b", "subject": "Newer, but its path cannot be read"})
    key = api.create_key([integration_id], ("read", "write"))
    commands = _commands(_document(api, "demo", integration_id))

    answers = {name: _run(api, command, key) for name, command in commands.items() if "/leak" not in name}
    assert {name: answer.status_code for name, answer in answers.items()} == dict.fromkeys(answers, 200)
    assert len(answers) == 7
    [one] = [answer for name, answer in answers.items() if "{external_id}" in name]
    assert one.json()["external_id"] == stored["id"]


def test_no_command_reads_a_record_that_does_not_exist(api: KeyApi) -> None:
    from app.kit import store

    integration_id = api.create_integration("demo")
    path = f"/demo-integration/{integration_id}/records/{{resource}}/{{external_id}}"

    def read_one() -> dict[str, Any]:
        operation: dict[str, Any] = _document(api, "demo", integration_id)["paths"][path]["get"]
        return operation

    assert "x-codeSamples" not in read_one()
    store.upsert(integration_id, "message", "m-9", {"id": "m-9", "subject": "Hello"})
    [sample] = read_one()["x-codeSamples"]
    assert "/records/message/m-9" in sample["source"]
    store.soft_delete(integration_id, "message", "m-9")
    assert "x-codeSamples" not in read_one()


def test_the_document_of_the_api_tab_test_is_real(api: KeyApi) -> None:
    """The API tab test copies these commands. Here the same ones are made by the server and run."""

    integration_id = api.create_integration("demo")
    key = api.create_key([integration_id], ("read", "write"))
    real = _commands(_document(api, "demo", integration_id))
    shown = _commands(json.loads(FRONTEND_DOCUMENT.read_text().replace(FRONTEND_ID, integration_id)))

    assert len(shown) == 3
    for name, command in shown.items():
        assert command == real[name]
        assert _run(api, command, key).status_code == 200


def test_access(api: KeyApi) -> None:
    from fakes.connectors import demo

    own = api.create_integration("demo")
    other = api.create_integration("demo")
    demo.ping_calls.clear()
    limited = bearer(api.create_key([own], ("read",)))
    no_read = bearer(api.create_key("all", ("write", "manage")))

    for page in ("openapi.json", "docs"):
        path = f"/demo-integration/{own}/{page}"
        assert api.admin.get(path).status_code == 200
        assert api.anonymous.get(path, headers=limited).status_code == 200
        assert api.anonymous.get(path).status_code == 401
        assert api.anonymous.get(path, headers=no_read).status_code == 403
        assert api.anonymous.get(f"/demo-integration/{other}/{page}", headers=limited).status_code == 403
        for missing in (f"/extra-integration/{own}/{page}", f"/demo-integration/x/{page}", f"/none-integration/{own}/{page}"):
            answer = api.admin.get(missing)
            assert answer.status_code == 404
            assert answer.json()["error"]["code"] == "integration_not_found"

        # The session opens the docs and nothing else.
        assert api.admin.post(path, headers=api.csrf).status_code == 401
        assert api.admin.get(f"{path}/more").status_code == 401
    assert api.admin.get(f"/demo-integration/{own}/ping").status_code == 401
    assert api.admin.get(f"/demo-integration/{own}/ping%3F/docs").status_code == 401
    assert demo.ping_calls == []

    # A person reads the docs before the integration works, too.
    with psycopg.connect(api.database_url) as connection:
        connection.execute("UPDATE integrations SET status = 'paused' WHERE id = %s", (own,))
    assert api.admin.get(f"/demo-integration/{own}/openapi.json").status_code == 200


def test_docs_page(api: KeyApi) -> None:
    integration_id = api.create_integration("demo")
    page = api.admin.get(f"/demo-integration/{integration_id}/docs")

    assert page.status_code == 200
    assert f"/demo-integration/{integration_id}/openapi.json" in page.text
    assert set(re.findall(r"/docs/assets/([\w.-]+)", page.text)) == {"swagger-ui-bundle.js", "swagger-ui.css"}
    assert not re.search(r"""(?:src|href)=["'](?:https?:)?//""", page.text)
    # Swagger UI starts from an inline script. Other connector paths keep the strict policy.
    assert "script-src 'self' 'unsafe-inline'" in page.headers["Content-Security-Policy"]
    ping = api.admin.get(f"/demo-integration/{integration_id}/ping")
    assert "unsafe-inline" not in ping.headers["Content-Security-Policy"]
