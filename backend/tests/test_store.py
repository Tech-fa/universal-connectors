from __future__ import annotations

import sys
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
import pytest

from conftest import TEST_MASTER_KEY, admin_environ, reset_database

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

MESSAGE_SCHEMA_DATA = {
    "id": "m-1",
    "subject": "Hello",
    "body": "World",
    "size": 12,
    "unread": True,
    "sent_at": "2026-01-02T03:04:05Z",
    "labels": ["inbox"],
}


def _prepare_store(postgres_database: str, monkeypatch: pytest.MonkeyPatch) -> uuid.UUID:
    from app.connectors.registry import load_registry
    from app.db import configure_engine, upgrade_to_head
    from app.settings import reset_settings_cache
    from app.store.schemas import sync_resource_schemas

    reset_database(postgres_database)
    for name, value in admin_environ().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DATABASE_URL", postgres_database)
    monkeypatch.setenv("MASTER_KEYS", TEST_MASTER_KEY)
    reset_settings_cache()
    configure_engine(postgres_database)
    upgrade_to_head()
    load_registry(["fakes.connectors.demo"])
    sync_resource_schemas()

    integration_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    with psycopg.connect(postgres_database) as connection:
        connection.execute(
            """
            INSERT INTO integrations (id, connector_slug, settings, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (integration_id, "demo", "{}", now, now),
        )
        connection.commit()
    return integration_id


@pytest.fixture
def store_db(
    postgres_database: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, uuid.UUID]]:
    from app.db import dispose_engine
    from app.settings import reset_settings_cache

    integration_id = _prepare_store(postgres_database, monkeypatch)
    try:
        yield postgres_database, integration_id
    finally:
        dispose_engine()
        reset_settings_cache()


def _rows(database_url: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            """
            SELECT id, integration_id, resource_type, external_id, data,
                   schema_version, provider_updated_at, created_at, updated_at, deleted_at
            FROM records
            ORDER BY created_at
            """
        ).fetchall()


def test_idempotent(store_db: tuple[str, uuid.UUID]) -> None:
    from app.kit import store

    database_url, integration_id = store_db
    first = store.upsert(integration_id, "message", "m-1", MESSAGE_SCHEMA_DATA)
    second = store.upsert(integration_id, "message", "m-1", dict(MESSAGE_SCHEMA_DATA))

    rows = _rows(database_url)
    assert len(rows) == 1
    assert first["id"] == second["id"]
    assert first["updated_at"] == second["updated_at"]
    assert rows[0][8] == first["updated_at"]
    assert rows[0][9] is None


def test_soft_delete(store_db: tuple[str, uuid.UUID]) -> None:
    from app.kit import store

    database_url, integration_id = store_db
    store.upsert(integration_id, "message", "m-1", MESSAGE_SCHEMA_DATA)
    store.soft_delete(integration_id, "message", "m-1")

    rows = _rows(database_url)
    assert len(rows) == 1
    assert rows[0][3] == "m-1"
    assert rows[0][9] is not None


def test_restore_soft_deleted_item(store_db: tuple[str, uuid.UUID]) -> None:
    from app.kit import store

    database_url, integration_id = store_db
    store.upsert(integration_id, "message", "m-1", MESSAGE_SCHEMA_DATA)
    store.soft_delete(integration_id, "message", "m-1")
    restored = store.upsert(integration_id, "message", "m-1", MESSAGE_SCHEMA_DATA)

    rows = _rows(database_url)
    assert len(rows) == 1
    assert rows[0][9] is None
    assert restored["deleted_at"] is None
    fetched = store.get(integration_id, "message", "m-1")
    assert fetched is not None
    assert fetched["deleted_at"] is None


def test_batch_upsert_and_soft_delete(store_db: tuple[str, uuid.UUID]) -> None:
    from app.kit import store

    database_url, integration_id = store_db
    items = [
        {"external_id": "m-1", "data": {**MESSAGE_SCHEMA_DATA, "id": "m-1"}},
        {"external_id": "m-2", "data": {**MESSAGE_SCHEMA_DATA, "id": "m-2", "subject": "Two"}},
    ]
    stored = store.upsert_many(integration_id, "message", items)
    assert len(stored) == 2
    store.soft_delete_many(integration_id, "message", ["m-1", "m-2"])

    rows = _rows(database_url)
    assert len(rows) == 2
    assert all(row[9] is not None for row in rows)


def test_rejects_data_that_breaks_json_schema(store_db: tuple[str, uuid.UUID]) -> None:
    from app.kit import store

    database_url, integration_id = store_db
    with pytest.raises(ValueError):
        store.upsert(integration_id, "message", "m-1", {"id": "m-1"})
    assert _rows(database_url) == []
