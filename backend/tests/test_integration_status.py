from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api

from app.errors import ApiError
from app.integrations.status import set_status
from app.vault import decrypt_secret

MISSING_REQUIRED = ("account_name", "api_token", "region")


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _manage(api: KeyApi) -> dict[str, str]:
    return bearer(api.create_key("all", ("read", "manage")))


def _history(api: KeyApi, integration_id: str) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url) as connection:
        rows = connection.execute(
            """
            SELECT old_status, new_status, reason, fix_hint, changed_at
            FROM integration_status_history
            WHERE integration_id = %s
            ORDER BY changed_at, id
            """,
            (integration_id,),
        ).fetchall()
    return [
        {
            "old_status": row[0],
            "new_status": row[1],
            "reason": row[2],
            "fix_hint": row[3],
            "changed_at": row[4],
        }
        for row in rows
    ]


def _status(api: KeyApi, integration_id: str) -> str:
    read = api.anonymous.get(f"/api/integrations/{integration_id}", headers=_manage(api))
    assert read.status_code == 200, read.text
    status: str = read.json()["status"]
    return status


def test_draft(api: KeyApi) -> None:
    headers = _manage(api)
    incomplete = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "demo", "name": "Half", "settings": {}},
        headers=headers,
    )
    assert incomplete.status_code == 422, incomplete.text
    details = incomplete.json()["error"]["details"]
    assert incomplete.json()["error"]["code"] == "validation_failed"
    assert {item["field"] for item in details} == set(MISSING_REQUIRED)
    assert len(details) == len(MISSING_REQUIRED)

    typed = api.anonymous.post(
        "/api/integrations",
        json={
            "connector_slug": "demo",
            "name": "Typed",
            "draft": True,
            "settings": {"page_size": "many"},
        },
        headers=headers,
    )
    assert typed.status_code == 422, typed.text
    assert typed.json()["error"]["code"] == "validation_failed"
    assert any(item["field"] == "page_size" for item in typed.json()["error"]["details"])

    saved = api.anonymous.post(
        "/api/integrations",
        json={
            "connector_slug": "demo",
            "name": "Half",
            "draft": True,
            "settings": {"account_name": "acme"},
        },
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    draft = saved.json()
    assert draft["status"] == "draft"
    assert draft["settings"]["account_name"] == "acme"
    assert draft["settings"]["api_token"] == {"set": False}

    ping_key = api.create_key("all", ("read",))
    blocked = api.anonymous.get(
        f"/demo-integration/{draft['id']}/ping",
        headers=bearer(ping_key),
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["code"] == "integration_not_ready"

    finished = api.anonymous.patch(
        f"/api/integrations/{draft['id']}",
        json={"settings": {"api_token": "token-value", "region": "us"}},
        headers=headers,
    )
    assert finished.status_code == 200, finished.text
    body = finished.json()
    assert body["status"] == "active"
    assert body["settings"]["account_name"] == "acme"
    assert body["test"]["ok"] is True

    redraft = api.anonymous.patch(
        f"/api/integrations/{draft['id']}",
        json={"draft": True, "settings": {"notes": "should-not-stick"}},
        headers=headers,
    )
    assert redraft.status_code == 409, redraft.text
    assert redraft.json()["error"]["code"] == "conflict"
    kept = api.anonymous.get(f"/api/integrations/{draft['id']}", headers=headers)
    assert kept.status_code == 200, kept.text
    assert kept.json()["status"] == "active"
    assert kept.json()["settings"].get("notes") in (None, "")


def test_submit(api: KeyApi) -> None:
    from app.connectors.registry import get_enabled

    headers = _manage(api)
    loaded = get_enabled("demo")
    assert loaded is not None
    calls: list[dict[str, Any]] = []
    original = loaded.connection_test

    def wrapped(settings: dict[str, Any]) -> Any:
        calls.append(dict(settings))
        return original(settings)

    loaded.connection_test = wrapped
    created = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "demo", "name": "Ready", "settings": DEMO_SETTINGS},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["status"] == "active"
    assert body["test"]["ok"] is True
    assert body["last_test"] == body["test"]
    assert len(calls) == 1
    assert calls[0]["api_token"] == DEMO_SETTINGS["api_token"]
    assert body["settings"]["api_token"]["set"] is True
    assert DEMO_SETTINGS["api_token"] not in str(body)

    integration_id = uuid.UUID(body["id"])
    assert decrypt_secret(integration_id, "api_token") == DEMO_SETTINGS["api_token"]
    with psycopg.connect(api.database_url) as connection:
        row = connection.execute(
            "SELECT ciphertext FROM integration_secrets WHERE integration_id = %s AND name = %s",
            (body["id"], "api_token"),
        ).fetchone()
    assert row is not None
    assert DEMO_SETTINGS["api_token"].encode() not in bytes(row[0])

    loaded.oauth = True
    connecting = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "demo", "name": "OAuth", "settings": DEMO_SETTINGS},
        headers=headers,
    )
    loaded.oauth = False
    assert connecting.status_code == 200, connecting.text
    assert connecting.json()["status"] == "connecting"
    waiting = api.anonymous.get(
        f"/demo-integration/{connecting.json()['id']}/ping",
        headers=bearer(api.create_key("all", ("read",))),
    )
    assert waiting.status_code == 409, waiting.text
    assert waiting.json()["error"]["code"] == "integration_not_ready"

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
    assert failed.json()["status"] == "error"
    assert failed.json()["test"]["ok"] is False
    assert failed.json()["last_error"]


def test_history(api: KeyApi) -> None:
    headers = _manage(api)
    created = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "demo", "name": "History", "settings": DEMO_SETTINGS},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    integration_id = created.json()["id"]

    paused = api.anonymous.post(f"/api/integrations/{integration_id}/pause", headers=headers)
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"

    resumed = api.anonymous.post(f"/api/integrations/{integration_id}/resume", headers=headers)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "active"

    failed = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {"account_name": "fail"}},
        headers=headers,
    )
    assert failed.status_code == 200, failed.text
    assert failed.json()["status"] == "error"

    recovered = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"settings": {"account_name": "acme"}},
        headers=headers,
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["status"] == "active"

    rows = _history(api, integration_id)
    assert [(row["old_status"], row["new_status"]) for row in rows] == [
        (None, "active"),
        ("active", "paused"),
        ("paused", "active"),
        ("active", "error"),
        ("error", "active"),
    ]
    for row in rows:
        assert row["reason"]
        assert row["changed_at"] is not None
        assert "fix_hint" in row

    before = len(rows)
    with pytest.raises(ApiError) as raised:
        set_status(uuid.UUID(integration_id), "connecting", reason="not allowed", fix_hint="stay")
    assert raised.value.code == "conflict"
    assert len(_history(api, integration_id)) == before
    assert _status(api, integration_id) == "active"

    api.anonymous.post(f"/api/integrations/{integration_id}/pause", headers=headers)
    paused_count = len(_history(api, integration_id))
    with pytest.raises(ApiError) as blocked:
        set_status(uuid.UUID(integration_id), "error", reason="no", fix_hint="resume first")
    assert blocked.value.code == "conflict"
    assert len(_history(api, integration_id)) == paused_count
    assert _status(api, integration_id) == "paused"


def test_pause(api: KeyApi) -> None:
    headers = _manage(api)
    created = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "demo", "name": "Pause", "settings": DEMO_SETTINGS},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    integration_id = created.json()["id"]
    key = api.create_key("all", ("read",))

    paused = api.anonymous.post(f"/api/integrations/{integration_id}/pause", headers=headers)
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"

    refused = api.anonymous.patch(
        f"/api/integrations/{integration_id}",
        json={"draft": True, "settings": {"notes": "paused-draft-note"}},
        headers=headers,
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "conflict"
    still = api.anonymous.get(f"/api/integrations/{integration_id}", headers=headers)
    assert still.status_code == 200, still.text
    assert still.json()["status"] == "paused"
    assert still.json()["settings"].get("notes") in (None, "")

    blocked = api.anonymous.get(f"/demo-integration/{integration_id}/ping", headers=bearer(key))
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["code"] == "integration_paused"

    resumed = api.anonymous.post(f"/api/integrations/{integration_id}/resume", headers=headers)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "active"

    working = api.anonymous.get(f"/demo-integration/{integration_id}/ping", headers=bearer(key))
    assert working.status_code == 200, working.text
    assert working.json() == {"status": "ok"}
