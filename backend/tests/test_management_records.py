from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from key_auth import KeyApi, bearer, running_key_api

MESSAGES: tuple[dict[str, Any], ...] = (
    {
        "id": "m-1",
        "subject": "Alpha",
        "body": "hello world",
        "size": 10,
        "unread": True,
        "sent_at": "2026-01-01T00:00:00Z",
        "labels": ["inbox"],
    },
    {
        "id": "m-2",
        "subject": "Beta",
        "body": "other text",
        "size": 20,
        "unread": False,
        "sent_at": "2026-02-01T00:00:00Z",
        "labels": ["sent"],
    },
)


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _seed(integration_id: str) -> None:
    from app.kit import store

    for message in MESSAGES:
        store.upsert(integration_id, "message", str(message["id"]), dict(message))


def test_session_lists_resources_and_filtered_records(api: KeyApi) -> None:
    integration_id = api.create_integration("demo")
    _seed(integration_id)

    resources = api.admin.get(f"/api/integrations/{integration_id}/resources")
    assert resources.status_code == 200, resources.text
    items = resources.json()["items"]
    assert items[0]["name"] == "message"
    assert items[0]["record_count"] == 2
    assert items[0]["searchable"] is True
    assert items[0]["fields"][:5] == ["id", "subject", "body", "size", "unread"]
    assert {field["path"] for field in items[0]["filterable_fields"]} >= {"subject", "size"}

    listed = api.admin.get(
        f"/api/integrations/{integration_id}/records/message",
        params={"subject[contains]": "Al"},
    )
    assert listed.status_code == 200, listed.text
    assert [item["external_id"] for item in listed.json()["items"]] == ["m-1"]

    one = api.admin.get(f"/api/integrations/{integration_id}/records/message/m-1")
    assert one.status_code == 200, one.text
    assert one.json()["data"]["subject"] == "Alpha"

    key = api.create_key("all", ("read",))
    keyed = api.anonymous.get(
        f"/api/integrations/{integration_id}/records/message",
        headers=bearer(key),
    )
    assert keyed.status_code == 200, keyed.text
    assert len(keyed.json()["items"]) == 2


def test_session_reads_one_record_whose_id_contains_a_slash(api: KeyApi) -> None:
    from app.kit import store

    integration_id = api.create_integration("demo")
    store.upsert(
        integration_id,
        "message",
        "a/b",
        {**MESSAGES[0], "id": "a/b", "subject": "Slash"},
    )

    listed = api.admin.get(f"/api/integrations/{integration_id}/records/message")
    assert listed.status_code == 200, listed.text
    assert [item["external_id"] for item in listed.json()["items"]] == ["a/b"]

    one = api.admin.get(f"/api/integrations/{integration_id}/records/message/a%2Fb")
    assert one.status_code == 200, one.text
    assert one.json()["external_id"] == "a/b"
    assert one.json()["data"]["subject"] == "Slash"
