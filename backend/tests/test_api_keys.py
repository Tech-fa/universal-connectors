from __future__ import annotations

import hashlib
import os
import re
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import TEST_MASTER_KEY, admin_environ, reset_database, sign_in

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

KEY_RE = re.compile(r"^ck_[A-Za-z0-9_-]{8}_[A-Za-z0-9_-]{32,}$")
LIST_FIELDS = (
    "name",
    "prefix",
    "scopes",
    "created_at",
    "last_used_at",
    "expires_at",
    "status",
)
DEFAULT_SCOPES = {"integrations": "all", "permissions": ["read", "write"]}


@pytest.fixture
def keys_client(postgres_database: str) -> Iterator[TestClient]:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    os.environ["MASTER_KEYS"] = TEST_MASTER_KEY

    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    try:
        with TestClient(app) as client:
            client.csrf_token = sign_in(client)  # type: ignore[attr-defined]
            client.database_url = postgres_database  # type: ignore[attr-defined]
            yield client
    finally:
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _csrf(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.csrf_token}  # type: ignore[attr-defined]


def _create_key(
    client: TestClient,
    *,
    name: str = "ci-bot",
    expires_at: str | None = None,
    scopes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": name, "scopes": scopes or DEFAULT_SCOPES}
    if expires_at is not None:
        payload["expires_at"] = expires_at
    response = client.post("/api/keys", json=payload, headers=_csrf(client))
    assert response.status_code == 201, response.text
    return response.json()


def _secret_part(full_key: str) -> str:
    return full_key[12:]


def _api_key_rows(database_url: str) -> tuple[list[str], list[tuple]]:
    with psycopg.connect(database_url) as connection:
        columns = [
            row[0]
            for row in connection.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'api_keys'
                ORDER BY ordinal_position
                """
            ).fetchall()
        ]
        rows = connection.execute("SELECT * FROM api_keys").fetchall()
        return columns, rows


def _assert_list_fields(item: dict[str, Any]) -> None:
    for field in LIST_FIELDS:
        assert field in item, f"missing field {field} in {item}"
    assert "key" not in item
    assert "secret" not in item
    assert "hash" not in item
    assert "key_hash" not in item


def test_create_shows_once(keys_client: TestClient) -> None:
    expires_at = (datetime.now(timezone.utc) + timedelta(days=30)).replace(microsecond=0)
    created = _create_key(
        keys_client,
        name="deploy",
        expires_at=expires_at.isoformat(),
        scopes={"integrations": "all", "permissions": ["read", "manage"]},
    )

    full_key = created["key"]
    assert KEY_RE.fullmatch(full_key), full_key
    prefix = created["prefix"]
    assert full_key.startswith(f"ck_{prefix}_")
    assert created["name"] == "deploy"
    assert created["scopes"]["integrations"] == "all"
    assert created["status"] == "active"

    columns, rows = _api_key_rows(keys_client.database_url)  # type: ignore[attr-defined]
    assert "prefix" in columns
    assert "key_hash" in columns
    assert "key" not in columns
    assert "secret" not in columns
    assert "full_key" not in columns
    assert len(rows) == 1
    row = dict(zip(columns, rows[0], strict=True))
    assert row["prefix"] == prefix
    expected_hash = hashlib.sha256(full_key.encode("utf-8")).hexdigest()
    assert row["key_hash"] == expected_hash
    for value in row.values():
        assert full_key not in str(value)
        assert _secret_part(full_key) not in str(value)


def test_key_not_shown_again(keys_client: TestClient) -> None:
    created = _create_key(keys_client, name="reader")
    full_key = created["key"]
    secret = _secret_part(full_key)
    key_id = created["id"]

    listed = keys_client.get("/api/keys")
    assert listed.status_code == 200, listed.text
    listed_body = listed.json()
    items = listed_body["keys"] if isinstance(listed_body, dict) else listed_body
    assert items
    listed_text = listed.text
    assert created["prefix"] in listed_text
    assert secret not in listed_text
    assert full_key not in listed_text
    for item in items:
        _assert_list_fields(item)
        assert item["prefix"] == created["prefix"]

    detail = keys_client.get(f"/api/keys/{key_id}")
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()
    _assert_list_fields(detail_body)
    assert detail_body["prefix"] == created["prefix"]
    assert secret not in detail.text
    assert full_key not in detail.text
    assert "key" not in detail_body


def test_list_fields(keys_client: TestClient) -> None:
    expires_at = (datetime.now(timezone.utc) + timedelta(days=7)).replace(microsecond=0)
    created = _create_key(
        keys_client,
        name="metrics",
        expires_at=expires_at.isoformat(),
        scopes={"integrations": ["int-1"], "permissions": ["read"]},
    )

    listed = keys_client.get("/api/keys")
    assert listed.status_code == 200, listed.text
    payload = listed.json()
    items = payload["keys"] if isinstance(payload, dict) else payload
    assert len(items) == 1
    item = items[0]
    _assert_list_fields(item)
    assert item["name"] == "metrics"
    assert item["prefix"] == created["prefix"]
    assert item["scopes"] == {"integrations": ["int-1"], "permissions": ["read"]}
    assert item["created_at"]
    assert item["last_used_at"] is None
    assert item["expires_at"]
    assert item["status"] == "active"


def test_revoke_and_rotate(keys_client: TestClient) -> None:
    first = _create_key(keys_client, name="rotate-me")
    revoked = keys_client.post(
        f"/api/keys/{first['id']}/revoke",
        headers=_csrf(keys_client),
    )
    assert revoked.status_code == 200, revoked.text
    revoked_body = revoked.json()
    assert revoked_body["status"] == "revoked"
    listed = keys_client.get("/api/keys").json()
    items = listed["keys"] if isinstance(listed, dict) else listed
    match = next(item for item in items if item["id"] == first["id"])
    assert match["status"] == "revoked"

    second = _create_key(
        keys_client,
        name="grace-key",
        scopes={"integrations": "demo", "permissions": ["write"]},
    )
    bad_grace = keys_client.post(
        f"/api/keys/{second['id']}/rotate",
        json={"grace_days": 8},
        headers=_csrf(keys_client),
    )
    assert bad_grace.status_code == 400

    rotated_zero = keys_client.post(
        f"/api/keys/{second['id']}/rotate",
        json={"grace_days": 0},
        headers=_csrf(keys_client),
    )
    assert rotated_zero.status_code == 200, rotated_zero.text
    zero_body = rotated_zero.json()
    new_key = zero_body["key"]
    assert KEY_RE.fullmatch(new_key), new_key
    assert zero_body["name"] == "grace-key"
    assert zero_body["scopes"] == {"integrations": "demo", "permissions": ["write"]}
    old_after_zero = keys_client.get(f"/api/keys/{second['id']}").json()
    assert old_after_zero["status"] == "revoked"

    third = _create_key(
        keys_client,
        name="keep-alive",
        scopes={"integrations": "all", "permissions": ["read"]},
    )
    rotated_grace = keys_client.post(
        f"/api/keys/{third['id']}/rotate",
        json={"grace_days": 1},
        headers=_csrf(keys_client),
    )
    assert rotated_grace.status_code == 200, rotated_grace.text
    grace_body = rotated_grace.json()
    assert KEY_RE.fullmatch(grace_body["key"])
    assert grace_body["name"] == "keep-alive"
    assert grace_body["scopes"] == {"integrations": "all", "permissions": ["read"]}
    old_during_grace = keys_client.get(f"/api/keys/{third['id']}").json()
    assert old_during_grace["status"] == "active"
    listed_after = keys_client.get("/api/keys").json()
    listed_items = listed_after["keys"] if isinstance(listed_after, dict) else listed_after
    old_listed = next(item for item in listed_items if item["id"] == third["id"])
    assert old_listed["status"] == "active"
    new_listed = next(item for item in listed_items if item["id"] == grace_body["id"])
    assert new_listed["status"] == "active"
    assert new_listed["prefix"] == grace_body["prefix"]
    assert _secret_part(grace_body["key"]) not in keys_client.get("/api/keys").text


def _set_column(client: TestClient, key_id: str, column: str, value: datetime) -> None:
    with psycopg.connect(client.database_url) as connection:  # type: ignore[attr-defined]
        connection.execute(f"UPDATE api_keys SET {column} = %s WHERE id = %s", (value, key_id))


def _get_column(client: TestClient, key_id: str, column: str) -> datetime:
    with psycopg.connect(client.database_url) as connection:  # type: ignore[attr-defined]
        row = connection.execute(
            f"SELECT {column} FROM api_keys WHERE id = %s", (key_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _rotate(client: TestClient, key_id: str, grace_days: int):
    return client.post(
        f"/api/keys/{key_id}/rotate", json={"grace_days": grace_days}, headers=_csrf(client)
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "   "},
        {"name": "n" * 256},
        {"name": "a\x00b"},
        {"scopes": {"integrations": "a\x00b", "permissions": ["read"]}},
        {"scopes": {"integrations": [], "permissions": ["read"]}},
        {"scopes": {"integrations": "all", "permissions": [{}]}},
        {"scopes": {"integrations": "all", "permissions": ["admin"]}},
        {"expires_at": "2020-01-01T00:00:00Z"},
    ],
)
def test_create_rejects_bad_input(keys_client: TestClient, overrides: dict[str, Any]) -> None:
    payload = {"name": "bad", "scopes": DEFAULT_SCOPES, **overrides}
    response = keys_client.post("/api/keys", json=payload, headers=_csrf(keys_client))
    assert response.status_code == 400, response.text
    assert keys_client.get("/api/keys").json()["keys"] == []


def test_old_key_stops_when_grace_ends_and_grace_is_never_extended(
    keys_client: TestClient,
) -> None:
    key = _create_key(keys_client)
    assert _rotate(keys_client, key["id"], 1).status_code == 200
    ends = _get_column(keys_client, key["id"], "grace_until")
    assert _rotate(keys_client, key["id"], 7).status_code == 200
    assert _get_column(keys_client, key["id"], "grace_until") == ends

    past = datetime.now(timezone.utc) - timedelta(seconds=1)
    _set_column(keys_client, key["id"], "grace_until", past)
    assert keys_client.get(f"/api/keys/{key['id']}").json()["status"] == "revoked"
    assert _rotate(keys_client, key["id"], 1).status_code == 400


def test_expired_key_cannot_be_rotated(keys_client: TestClient) -> None:
    key = _create_key(keys_client)
    past = datetime.now(timezone.utc) - timedelta(seconds=1)
    _set_column(keys_client, key["id"], "expires_at", past)
    assert keys_client.get(f"/api/keys/{key['id']}").json()["status"] == "expired"
    assert _rotate(keys_client, key["id"], 1).status_code == 400
    assert len(keys_client.get("/api/keys").json()["keys"]) == 1


def test_second_revoke_keeps_the_first_time(keys_client: TestClient) -> None:
    key = _create_key(keys_client)
    url = f"/api/keys/{key['id']}/revoke"
    assert keys_client.post(url, headers=_csrf(keys_client)).status_code == 200
    revoked_at = _get_column(keys_client, key["id"], "revoked_at")
    again = keys_client.post(url, headers=_csrf(keys_client))
    assert again.status_code == 200
    assert again.json()["status"] == "revoked"
    assert _get_column(keys_client, key["id"], "revoked_at") == revoked_at
