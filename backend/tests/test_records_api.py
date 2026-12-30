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
from psycopg.types.json import Jsonb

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
    {
        "id": "m-3",
        "subject": "Alpine",
        "body": "hello there",
        "size": 30,
        "unread": True,
        "sent_at": "2026-03-01T00:00:00Z",
        "labels": ["inbox", "starred"],
    },
    {
        "id": "m-4",
        "subject": "Gamma",
        "body": "none",
        "size": 40,
        "unread": False,
        "sent_at": "2026-04-01T00:00:00Z",
        "labels": ["trash"],
    },
)

ALLOWED_FILTER_FIELDS = ["labels", "sent_at", "size", "subject", "unread"]
SEARCH_ROWS = 2_000


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _ids(response_body: dict[str, Any]) -> list[str]:
    return [item["external_id"] for item in response_body["items"]]


def _seed_messages(integration_id: str) -> None:
    from app.kit import store

    for message in MESSAGES:
        store.upsert(integration_id, "message", str(message["id"]), dict(message))


def _list(
    api: KeyApi,
    integration_id: str,
    key: dict[str, Any],
    resource: str = "message",
    **params: Any,
) -> Any:
    return api.anonymous.get(
        f"/demo-integration/{integration_id}/records/{resource}",
        params=params,
        headers=bearer(key),
    )


def test_filters(api: KeyApi) -> None:
    integration_id = api.create_integration("demo")
    key = api.create_key("all", ("read",))
    _seed_messages(integration_id)

    cases = {
        "eq": ({"subject": "Alpha"}, ["m-1"]),
        "in": ({"subject[in]": "Alpha,Beta"}, ["m-1", "m-2"]),
        "gt": ({"size[gt]": "20"}, ["m-3", "m-4"]),
        "gte": ({"size[gte]": "20"}, ["m-2", "m-3", "m-4"]),
        "lt": ({"size[lt]": "20"}, ["m-1"]),
        "lte": ({"size[lte]": "20"}, ["m-1", "m-2"]),
        "contains": ({"subject[contains]": "Al"}, ["m-1", "m-3"]),
    }
    for operator, (params, expected) in cases.items():
        response = _list(api, integration_id, key, **params, sort="size")
        assert response.status_code == 200, (operator, response.text)
        assert _ids(response.json()) == expected, operator

    labels = _list(api, integration_id, key, **{"labels[contains]": "starred"})
    assert labels.status_code == 200, labels.text
    assert _ids(labels.json()) == ["m-3"]

    ordered = _list(api, integration_id, key, sort="-size")
    assert ordered.status_code == 200, ordered.text
    assert _ids(ordered.json()) == ["m-4", "m-3", "m-2", "m-1"]

    chosen = _list(api, integration_id, key, subject="Alpha", fields="subject,size")
    assert chosen.status_code == 200, chosen.text
    items = chosen.json()["items"]
    assert len(items) == 1
    assert items[0]["external_id"] == "m-1"
    assert items[0]["data"] == {"subject": "Alpha", "size": 10}

    one = api.anonymous.get(
        f"/demo-integration/{integration_id}/records/message/m-1",
        headers=bearer(key),
    )
    assert one.status_code == 200, one.text
    assert one.json()["external_id"] == "m-1"
    assert one.json()["data"]["subject"] == "Alpha"

    from app.kit import store

    store.soft_delete(integration_id, "message", "m-4")
    hidden = _list(api, integration_id, key, sort="size")
    assert hidden.status_code == 200, hidden.text
    assert "m-4" not in _ids(hidden.json())
    shown = _list(api, integration_id, key, include_deleted="true", sort="size")
    assert shown.status_code == 200, shown.text
    assert "m-4" in _ids(shown.json())

    store.upsert(
        integration_id,
        "message",
        "m-null",
        {
            "id": "m-null",
            "subject": "NoSize",
            "body": "missing size",
            "unread": False,
            "sent_at": "2026-05-01T00:00:00Z",
            "labels": ["inbox"],
        },
    )
    for sort in ("size", "-size", "id", "-id"):
        seen: list[str] = []
        cursor = None
        for _ in range(10):
            page_params: dict[str, Any] = {"sort": sort, "limit": 1}
            if cursor:
                page_params["cursor"] = cursor
            page = _list(api, integration_id, key, **page_params)
            assert page.status_code == 200, page.text
            body = page.json()
            seen.extend(_ids(body))
            cursor = body["next_cursor"]
            if cursor is None:
                break
        assert "m-null" in seen, (sort, seen)
        assert len(seen) == len(set(seen)), (sort, seen)
        assert set(seen) == {"m-1", "m-2", "m-3", "m-null"}, (sort, seen)


def test_changed_since(api: KeyApi) -> None:
    from app.kit import store

    integration_id = api.create_integration("demo")
    key = api.create_key("all", ("read",))
    _seed_messages(integration_id)

    since = datetime.now(timezone.utc)
    later = since + timedelta(seconds=5)
    store.upsert(
        integration_id,
        "message",
        "m-5",
        {**MESSAGES[0], "id": "m-5", "subject": "Added"},
    )
    store.upsert(
        integration_id,
        "message",
        "m-2",
        {**MESSAGES[1], "subject": "Beta changed"},
    )
    store.soft_delete(integration_id, "message", "m-3")

    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE records SET updated_at = %s WHERE external_id = ANY(%s)",
            (later, ["m-2", "m-3", "m-5"]),
        )
        connection.execute(
            "UPDATE records SET deleted_at = %s WHERE external_id = %s",
            (later, "m-3"),
        )
        connection.commit()

    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {
            "changed_since": since.isoformat(),
            "limit": 1,
        }
        if cursor:
            params["cursor"] = cursor
        response = _list(api, integration_id, key, **params)
        assert response.status_code == 200, response.text
        body = response.json()
        pages += 1
        for item in body["items"]:
            seen.append(item["external_id"])
            if item["external_id"] == "m-3":
                assert item["deleted_at"] is not None
                assert "data" not in item or item["data"] is None
        cursor = body["next_cursor"]
        if cursor is None:
            break
        assert pages < 10

    assert len(seen) == len(set(seen))
    assert set(seen) == {"m-2", "m-3", "m-5"}


def test_string_list_eq_and_sort_are_refused(api: KeyApi) -> None:
    integration_id = api.create_integration("demo")
    key = api.create_key("all", ("read",))
    _seed_messages(integration_id)

    contains = _list(api, integration_id, key, **{"labels[contains]": "inbox"})
    assert contains.status_code == 200, contains.text
    assert sorted(_ids(contains.json())) == ["m-1", "m-3"]

    for params in (
        {"labels": "inbox"},
        {"labels[eq]": "inbox"},
        {"sort": "labels", "limit": 1},
        {"sort": "-labels", "limit": 1},
    ):
        response = _list(api, integration_id, key, **params)
        assert response.status_code == 400, (params, response.text)
        assert response.json()["error"]["code"] == "invalid_request", (params, response.text)


def test_values_postgres_cannot_hold_are_refused(api: KeyApi) -> None:
    integration_id = api.create_integration("demo")
    _seed_messages(integration_id)
    key = api.create_key("all", ("read",))

    def cursor(value: str) -> str:
        pair = json.dumps([value, str(uuid.uuid4())])
        return base64.urlsafe_b64encode(pair.encode()).decode().rstrip("=")

    for params, code in (
        ({"size": "1e200000"}, "invalid_request"),
        ({"size": "1e-200000"}, "invalid_request"),
        ({"sent_at[gt]": "0001-01-01T00:00:00+23:00"}, "invalid_request"),
        ({"changed_since": "9999-12-31T23:59:59-23:00"}, "invalid_request"),
        ({"sort": "subject", "cursor": cursor("a\x00")}, "invalid_cursor"),
        ({"sort": "subject", "cursor": cursor("\ud800")}, "invalid_cursor"),
        ({"sort": "size", "cursor": cursor("1e200000")}, "invalid_cursor"),
    ):
        response = _list(api, integration_id, key, **params)
        assert (response.status_code, response.json()["error"]["code"]) == (400, code), params


def test_read_one_record_whose_id_contains_a_slash(api: KeyApi) -> None:
    from app.kit import store

    integration_id = api.create_integration("demo")
    key = api.create_key("all", ("read",))
    store.upsert(
        integration_id,
        "message",
        "a/b",
        {**MESSAGES[0], "id": "a/b", "subject": "Slash"},
    )

    listed = _list(api, integration_id, key)
    assert listed.status_code == 200, listed.text
    assert "a/b" in _ids(listed.json())

    one = api.anonymous.get(
        f"/demo-integration/{integration_id}/records/message/a%2Fb",
        headers=bearer(key),
    )
    assert one.status_code == 200, one.text
    assert one.json()["external_id"] == "a/b"
    assert one.json()["data"]["subject"] == "Slash"


def test_unknown_field(api: KeyApi) -> None:
    integration_id = api.create_integration("demo")
    key = api.create_key("all", ("read",))
    _seed_messages(integration_id)

    response = _list(api, integration_id, key, body="hello")
    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    details = error["details"]
    allowed = details["allowed_fields"] if isinstance(details, dict) else details
    assert sorted(allowed) == ALLOWED_FILTER_FIELDS


def test_search(api: KeyApi) -> None:
    integration_id = api.create_integration("demo")
    key = api.create_key("all", ("read",))
    _seed_messages(integration_id)

    matched = _list(api, integration_id, key, q="hello", unread="true")
    assert matched.status_code == 200, matched.text
    assert sorted(_ids(matched.json())) == ["m-1", "m-3"]

    missed = _list(api, integration_id, key, q="hello", unread="false")
    assert missed.status_code == 200, missed.text
    assert _ids(missed.json()) == []

    extra_id = api.create_integration("extra")
    no_search = api.anonymous.get(
        f"/extra-integration/{extra_id}/records/row",
        params={"q": "hello"},
        headers=bearer(key),
    )
    assert no_search.status_code == 400, no_search.text

    now = datetime.now(timezone.utc)
    filler = []
    integration_uuid = uuid.UUID(integration_id)
    for index in range(SEARCH_ROWS):
        filler.append(
            (
                uuid.uuid4(),
                integration_uuid,
                "message",
                f"fill-{index}",
                Jsonb(
                    {
                        "id": f"fill-{index}",
                        "subject": f"filler-{index}",
                        "body": "padding text for search",
                        "size": index,
                        "unread": False,
                        "sent_at": "2026-01-01T00:00:00Z",
                        "labels": ["inbox"],
                    }
                ),
                1,
                now,
                now,
                now,
            )
        )
    with psycopg.connect(api.database_url) as connection:
        with connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO records (
                    id, integration_id, resource_type, external_id, data,
                    schema_version, provider_updated_at, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                filler,
            )
        connection.execute("ANALYZE records")
        plan_rows = connection.execute(
            """
            EXPLAIN
            SELECT id FROM records
            WHERE resource_type = 'message'
              AND to_tsvector(
                    'simple',
                    coalesce(data->>'subject', '') || ' ' || coalesce(data->>'body', '')
                  ) @@ plainto_tsquery('simple', %s)
            """,
            ("hello",),
        ).fetchall()
        connection.commit()
    plan = "\n".join(row[0] for row in plan_rows)
    used_index = "Index Scan" in plan or "Bitmap Index Scan" in plan or "Bitmap Heap Scan" in plan
    assert used_index, plan
    assert "to_tsvector" in plan.lower() or "recs_" in plan or "rec_" in plan
