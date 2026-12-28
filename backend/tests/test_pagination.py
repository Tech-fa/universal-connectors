from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from key_auth import KeyApi, bearer, running_key_api

LISTS = ("/api/keys", "/api/call-log", "/api/connectors", "/api/integrations")


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def seed_calls(api: KeyApi, count: int) -> tuple[str, list[str]]:
    """Insert calls of one key and return its id and the call ids, newest first.

    Three calls share each time, so the order also depends on the id.
    """

    key_id = uuid.uuid4()
    start = datetime.now(timezone.utc)
    rows = [(uuid.uuid4(), start + timedelta(microseconds=number // 3), key_id) for number in range(count)]
    with psycopg.connect(api.database_url) as connection:
        connection.cursor().executemany(
            """
            INSERT INTO api_call_log (id, time, key_id, method, path, status, duration_ms, request_id)
            VALUES (%s, %s, %s, 'GET', '/api/seeded', 200, 1, 'seeded')
            """,
            rows,
        )
    newest_first = sorted(rows, key=lambda row: (row[1], row[0]), reverse=True)
    return str(key_id), [str(row[0]) for row in newest_first]


def read_pages(api: KeyApi, path: str, **params: Any) -> list[list[dict[str, Any]]]:
    pages = []
    cursor = None
    while True:
        query = {**params, **({"cursor": cursor} if cursor else {})}
        response = api.admin.get(path, params=query)
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"items", "next_cursor"}
        pages.append(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            return pages


def test_walk(api: KeyApi) -> None:
    key_id, expected = seed_calls(api, 120)
    pages = read_pages(api, "/api/call-log", key_id=key_id)
    assert [len(page) for page in pages] == [50, 50, 20]
    assert [item["id"] for page in pages for item in page] == expected


def test_last_page_that_is_full_has_no_cursor(api: KeyApi) -> None:
    key_id, expected = seed_calls(api, 100)
    assert [len(page) for page in read_pages(api, "/api/call-log", key_id=key_id)] == [50, 50]
    [page] = read_pages(api, "/api/call-log", key_id=key_id, limit=500)
    assert [item["id"] for item in page] == expected


def test_new_rows_do_not_shift_the_next_page(api: KeyApi) -> None:
    key_id, expected = seed_calls(api, 4)
    first = api.admin.get("/api/call-log", params={"key_id": key_id, "limit": 2}).json()
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            """
            INSERT INTO api_call_log (id, time, key_id, method, path, status, duration_ms, request_id)
            VALUES (%s, now() + interval '1 hour', %s, 'GET', '/api/new', 200, 1, 'new')
            """,
            (uuid.uuid4(), key_id),
        )
    params = {"key_id": key_id, "limit": 2, "cursor": first["next_cursor"]}
    second = api.admin.get("/api/call-log", params=params).json()
    assert [item["id"] for item in first["items"] + second["items"]] == expected
    assert second["next_cursor"] is None


def test_keys_and_connectors_page_the_same_way(api: KeyApi) -> None:
    created = [api.create_key()["id"] for _ in range(5)]
    pages = read_pages(api, "/api/keys", limit=2)
    assert [len(page) for page in pages] == [2, 2, 1]
    assert [item["id"] for page in pages for item in page] == created[::-1]

    pages = read_pages(api, "/api/connectors", limit=1)
    assert [len(page) for page in pages] == [1, 1]
    assert {item["slug"] for page in pages for item in page} == {"demo", "extra"}


def encoded(value: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


@pytest.mark.parametrize("path", LISTS)
def test_bad_input(api: KeyApi, path: str) -> None:
    some_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    bad_cursors = [
        "",
        "nonsense",
        "a",
        "é",
        "a b+/",
        "[" * 4000,
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
        base64.urlsafe_b64encode(b"[" * 20000).decode(),
        encoded(None),
        encoded([]),
        encoded({"value": 1}),
        encoded([now, some_id, "more"]),
        encoded([None, some_id]),
        encoded([1, some_id]),
        encoded(["a\x00b", some_id]),
        encoded(["\ud800", some_id]),
        encoded([now, 1]),
    ]
    if path != "/api/connectors":  # its sort value and id are plain text
        bad_cursors += [
            encoded(["yesterday", some_id]),
            encoded(["2026-12-20T08:30:00", some_id]),
            encoded(["0001-01-01T00:00:00+14:00", some_id]),
            encoded([now, "not-an-id"]),
        ]
    cases = [({"limit": limit}, "invalid_limit") for limit in ("501", "0", "-1")]
    cases += [({"cursor": cursor}, "invalid_cursor") for cursor in bad_cursors]
    for params, code in cases:
        response = api.admin.get(path, params=params)
        assert response.status_code == 400, (params, response.text)
        error = response.json()["error"]
        assert set(error) == {"code", "message", "hint", "details", "request_id"}
        assert error["code"] == code
        assert error["hint"]

    assert api.admin.get(path, params={"limit": "many"}).status_code == 422


def test_cursor_is_opaque_text_with_the_last_value_and_id(api: KeyApi) -> None:
    key_id, expected = seed_calls(api, 2)
    body = api.admin.get("/api/call-log", params={"key_id": key_id, "limit": 1}).json()
    cursor = body["next_cursor"]
    decoded = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    assert datetime.fromisoformat(decoded[0]) == datetime.fromisoformat(body["items"][0]["time"])
    assert decoded[1] == expected[0]

    # An offset that Python allows but Postgres does not.
    odd = encoded([datetime.now(timezone(timedelta(hours=23, minutes=59))).isoformat(), decoded[1]])
    assert api.admin.get("/api/call-log", params={"cursor": odd}).status_code == 200


def test_access_is_checked_before_the_page(api: KeyApi) -> None:
    writer = bearer(api.create_key("all", ("write",)))
    for path in LISTS:
        assert api.anonymous.get(path, params={"limit": 501}, headers=writer).status_code == 403
