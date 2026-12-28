from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api

LISTED_FIELDS = {
    "id",
    "connector_slug",
    "name",
    "status",
    "settings",
    "created_at",
    "updated_at",
    "last_sync_at",
    "last_error",
}
LONG_SECRET = "hidden-secret-value-uc49"
NEW_SECRET = "replacement-secret-uc49"
SHORT_SECRET = "short-token"


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _manage(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read", "manage")))


def _create(
    api: KeyApi,
    headers: dict[str, str],
    *,
    name: str,
    settings: dict[str, Any] | None = None,
    slug: str = "demo",
) -> dict[str, Any]:
    response = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": slug, "name": name, "settings": settings or DEMO_SETTINGS},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _answers_contain(secret: str, *payloads: Any) -> int:
    blob = json.dumps(payloads)
    return blob.count(secret)


def test_crud(api: KeyApi) -> None:
    headers = _manage(api)
    first = _create(
        api,
        headers,
        name="Gmail one",
        settings={**DEMO_SETTINGS, "account_name": "one", "notes": "first"},
    )
    second = _create(
        api,
        headers,
        name="Gmail two",
        settings={**DEMO_SETTINGS, "account_name": "two", "notes": "second"},
    )

    assert uuid.UUID(first["id"]) != uuid.UUID(second["id"])
    listed = api.anonymous.get("/api/integrations", headers=headers)
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert {item["id"] for item in items} == {first["id"], second["id"]}
    for item in items:
        assert LISTED_FIELDS <= set(item)

    read_first = api.anonymous.get(f"/api/integrations/{first['id']}", headers=headers)
    read_second = api.anonymous.get(f"/api/integrations/{second['id']}", headers=headers)
    assert read_first.status_code == 200, read_first.text
    assert read_second.status_code == 200, read_second.text
    assert LISTED_FIELDS <= set(read_first.json())
    assert read_first.json()["name"] == "Gmail one"
    assert read_second.json()["name"] == "Gmail two"
    assert read_first.json()["settings"]["account_name"] == "one"
    assert read_second.json()["settings"]["account_name"] == "two"
    assert read_first.json()["settings"]["notes"] == "first"
    assert read_second.json()["settings"]["notes"] == "second"

    changed = api.anonymous.patch(
        f"/api/integrations/{first['id']}",
        json={"name": "Gmail one edited", "settings": {"notes": "changed"}},
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    body = changed.json()
    assert body["id"] == first["id"]
    assert body["name"] == "Gmail one edited"
    assert body["settings"]["notes"] == "changed"
    assert body["settings"]["account_name"] == "one"

    unchanged = api.anonymous.get(f"/api/integrations/{second['id']}", headers=headers).json()
    assert unchanged["id"] == second["id"]
    assert unchanged["name"] == "Gmail two"
    assert unchanged["settings"]["account_name"] == "two"
    assert unchanged["settings"]["notes"] == "second"

    demo_only = api.anonymous.get("/api/integrations", params={"connector": "demo"}, headers=headers)
    extra = _create(api, headers, name="Extra", settings={"title": "x"}, slug="extra")
    filtered = api.anonymous.get("/api/integrations", params={"connector": "extra"}, headers=headers)
    assert {item["id"] for item in demo_only.json()["items"]} == {first["id"], second["id"]}
    assert [item["id"] for item in filtered.json()["items"]] == [extra["id"]]
    active = api.anonymous.get("/api/integrations", params={"status": "active"}, headers=headers)
    paused = api.anonymous.get("/api/integrations", params={"status": "paused"}, headers=headers)
    assert {item["id"] for item in active.json()["items"]} == {first["id"], second["id"], extra["id"]}
    assert paused.json()["items"] == []


def test_secret_hidden(api: KeyApi) -> None:
    headers = _manage(api)
    created = _create(
        api,
        headers,
        name="Secret",
        settings={**DEMO_SETTINGS, "api_token": LONG_SECRET},
    )
    listed = api.anonymous.get("/api/integrations", headers=headers)
    read = api.anonymous.get(f"/api/integrations/{created['id']}", headers=headers)
    patched = api.anonymous.patch(
        f"/api/integrations/{created['id']}",
        json={"name": "Secret renamed"},
        headers=headers,
    )
    assert listed.status_code == 200, listed.text
    assert read.status_code == 200, read.text
    assert patched.status_code == 200, patched.text

    answers = [created, listed.json(), read.json(), patched.json()]
    assert _answers_contain(LONG_SECRET, *answers) == 0
    token = read.json()["settings"]["api_token"]
    assert token == {"set": True, "last4": LONG_SECRET[-4:]}
    listed_token = next(item["settings"]["api_token"] for item in listed.json()["items"])
    assert listed_token == {"set": True, "last4": LONG_SECRET[-4:]}

    short = _create(
        api,
        headers,
        name="Short",
        settings={**DEMO_SETTINGS, "api_token": SHORT_SECRET, "account_name": "short"},
    )
    short_read = api.anonymous.get(f"/api/integrations/{short['id']}", headers=headers).json()
    assert short_read["settings"]["api_token"] == {"set": True}
    assert _answers_contain(SHORT_SECRET, short, short_read) == 0

    from app.connectors.registry import get_enabled

    loaded = get_enabled("demo")
    assert loaded is not None
    loaded.form_schema["properties"]["mapping_file"]["x-ui"]["secret"] = True
    file_secret = "file-secret-contents-uc49"
    filed = _create(
        api,
        headers,
        name="File",
        settings={**DEMO_SETTINGS, "account_name": "file", "mapping_file": file_secret},
    )
    filed_read = api.anonymous.get(f"/api/integrations/{filed['id']}", headers=headers).json()
    assert filed_read["settings"]["mapping_file"] == {"set": True}
    assert _answers_contain(file_secret, filed, filed_read) == 0


def test_secret_update(api: KeyApi) -> None:
    from app.connectors.registry import get_enabled
    from app.vault import decrypt_secret

    headers = _manage(api)
    created = _create(
        api,
        headers,
        name="Keep",
        settings={**DEMO_SETTINGS, "api_token": LONG_SECRET},
    )
    integration_id = created["id"]

    loaded = get_enabled("demo")
    assert loaded is not None
    seen: list[dict[str, Any]] = []
    original = loaded.connection_test

    def wrapped(settings: dict[str, Any]) -> Any:
        seen.append(dict(settings))
        return original(settings)

    loaded.connection_test = wrapped

    kept = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {"api_token": "", "notes": "kept"}},
        headers=headers,
    )
    assert kept.status_code == 200, kept.text
    omitted = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {"notes": "still-kept"}},
        headers=headers,
    )
    assert omitted.status_code == 200, omitted.text
    replaced = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {"api_token": NEW_SECRET}},
        headers=headers,
    )
    assert replaced.status_code == 200, replaced.text

    assert [call["api_token"] for call in seen] == [LONG_SECRET, LONG_SECRET, NEW_SECRET]
    assert decrypt_secret(uuid.UUID(integration_id), "api_token") == NEW_SECRET
    assert _answers_contain(LONG_SECRET, kept.json(), omitted.json(), replaced.json()) == 0
    assert _answers_contain(NEW_SECRET, kept.json(), omitted.json(), replaced.json()) == 0

    echoed = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": replaced.json()["settings"]},
        headers=headers,
    )
    assert echoed.status_code == 200, echoed.text
    assert decrypt_secret(uuid.UUID(integration_id), "api_token") == NEW_SECRET
    assert echoed.json()["settings"]["api_token"] == {"set": True, "last4": NEW_SECRET[-4:]}
    assert seen[-1]["api_token"] == NEW_SECRET

    loaded.form_schema["properties"]["mapping_file"]["x-ui"]["secret"] = True
    with_file = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {"mapping_file": "optional-file-secret"}},
        headers=headers,
    )
    assert with_file.status_code == 200, with_file.text
    gone = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {"mapping_file": None}},
        headers=headers,
    )
    assert gone.status_code == 200, gone.text
    read = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers).json()
    assert read["settings"]["mapping_file"] == {"set": False}


def test_retest(api: KeyApi) -> None:
    from app.connectors.registry import get_enabled

    headers = _manage(api)
    created = _create(api, headers, name="Retest")
    loaded = get_enabled("demo")
    assert loaded is not None
    calls: list[dict[str, Any]] = []
    original = loaded.connection_test

    def wrapped(settings: dict[str, Any]) -> Any:
        calls.append(dict(settings))
        return original(settings)

    loaded.connection_test = wrapped
    first = api.anonymous.patch(
        f"/api/integrations/{created['id']}",
        json={"settings": {"region": "eu"}},
        headers=headers,
    )
    second = api.anonymous.patch(
        f"/api/integrations/{created['id']}",
        json={"settings": {"account_name": "fail"}},
        headers=headers,
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert len(calls) == 2
    assert first.json()["test"]["ok"] is True
    assert second.json()["test"]["ok"] is False
    assert first.json()["last_test"] == first.json()["test"]
    assert second.json()["settings"]["region"] == "eu"


def test_error_hint_and_delete(api: KeyApi) -> None:
    headers = _manage(api)
    failed = api.anonymous.post(
        "/api/integrations",
        json={
            "connector_slug": "demo",
            "name": "Broken",
            "settings": {**DEMO_SETTINGS, "account_name": "fail"},
        },
        headers=headers,
    )
    assert failed.status_code == 200, failed.text
    body = failed.json()
    assert body["status"] == "error"
    assert body["last_error"]
    assert body["last_error_hint"]

    removed = api.anonymous.delete(f"/api/integrations/{body['id']}", headers=headers)
    assert removed.status_code == 204, removed.text
    missing = api.anonymous.get(f"/api/integrations/{body['id']}", headers=headers)
    assert missing.status_code == 404
