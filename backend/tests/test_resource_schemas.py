from __future__ import annotations

import os
import sys
import uuid
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from conftest import BACKEND_DIR, TEST_MASTER_KEY, admin_environ, reset_database

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

RECORD_COUNT = 50_000
FIELD_FILTERS = {
    "string": ("subject", "(data->>'subject') = %s", "needle-subject"),
    "number": ("size", "((data->>'size')::numeric) = %s", 424242),
    "boolean": ("unread", "((data->>'unread')::boolean) = %s", True),
    "datetime": (
        "sent_at",
        "uc_immutable_timestamptz(data->>'sent_at') = %s",
        datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc),
    ),
    "string list": ("labels", "(data->'labels') @> %s::jsonb", '["needle-label"]'),
}


def alembic_head() -> str:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def _start_app(postgres_database: str) -> Generator[TestClient]:
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    os.environ["MASTER_KEYS"] = TEST_MASTER_KEY

    from app.connectors import registry
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["fakes.connectors.demo"]
    try:
        with TestClient(app) as client:
            yield client
    finally:
        registry.CONNECTORS[:] = original
        registry.load_registry()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _index_defs(database_url: str) -> list[tuple[str, str]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'records'"
        ).fetchall()


def _applied_revision(database_url: str) -> str:
    with psycopg.connect(database_url) as connection:
        row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    assert row is not None
    return str(row[0])


def test_new_field(postgres_database: str) -> None:
    from fakes.connectors import demo

    from app.connectors.base import FilterableField, ResourceType

    reset_database(postgres_database)
    original_types = list(demo.resource_types)
    client_cm = _start_app(postgres_database)
    client = next(client_cm)
    try:
        assert client.get("/api/health").status_code == 200
        head_before = _applied_revision(postgres_database)
        assert head_before == alembic_head()
    finally:
        client_cm.close()

    message = demo.resource_types[0]
    demo.resource_types = [
        ResourceType(
            name=message.name,
            schema=message.schema,
            filterable_fields=tuple(message.filterable_fields)
            + (FilterableField(path="body", type="string"),),
            schema_version=message.schema_version,
        )
    ]
    try:
        client_cm = _start_app(postgres_database)
        client = next(client_cm)
        try:
            assert client.get("/api/health").status_code == 200
            defs = _index_defs(postgres_database)
            assert any("body" in indexdef for _name, indexdef in defs)
            assert _applied_revision(postgres_database) == head_before
            assert alembic_head() == head_before
        finally:
            client_cm.close()
    finally:
        demo.resource_types = original_types


def test_index_used(postgres_database: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.connectors.registry import load_registry
    from app.db import configure_engine, dispose_engine, upgrade_to_head
    from app.settings import reset_settings_cache
    from app.store.schemas import sync_resource_schemas

    reset_database(postgres_database)
    for name, value in admin_environ().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DATABASE_URL", postgres_database)
    monkeypatch.setenv("MASTER_KEYS", TEST_MASTER_KEY)
    reset_settings_cache()
    configure_engine(postgres_database)
    try:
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
            rows = []
            for index in range(RECORD_COUNT):
                sent_at = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=index)
                subject = "needle-subject" if index == 17 else f"subject-{index}"
                size = 424242 if index == 17 else index
                unread = index == 17
                labels = ["needle-label"] if index == 17 else ["inbox"]
                if index == 17:
                    sent_at = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
                rows.append(
                    (
                        uuid.uuid4(),
                        integration_id,
                        "message",
                        f"m-{index}",
                        Jsonb(
                            {
                                "id": f"m-{index}",
                                "subject": subject,
                                "body": "body",
                                "size": size,
                                "unread": unread,
                                "sent_at": sent_at.isoformat().replace("+00:00", "Z"),
                                "labels": labels,
                            }
                        ),
                        1,
                        sent_at,
                        now,
                        now,
                    )
                )
            with connection.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO records (
                        id, integration_id, resource_type, external_id, data,
                        schema_version, provider_updated_at, created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    rows,
                )
            connection.execute("ANALYZE records")
            connection.commit()

            for field_type, (_path, predicate, needle) in FIELD_FILTERS.items():
                plan_rows = connection.execute(
                    f"EXPLAIN SELECT id FROM records WHERE resource_type = %s AND {predicate}",
                    ("message", needle),
                ).fetchall()
                plan = "\n".join(row[0] for row in plan_rows)
                used_index = "Index Scan" in plan or "Bitmap Index Scan" in plan
                assert used_index, f"{field_type} did not use an index:\n{plan}"
    finally:
        dispose_engine()
        reset_settings_cache()


def test_field_type_change_rebuilds_index(postgres_database: str) -> None:
    from fakes.connectors import demo

    from app.connectors.base import FilterableField, ResourceType

    reset_database(postgres_database)
    original_types = list(demo.resource_types)
    client_cm = _start_app(postgres_database)
    client = next(client_cm)
    try:
        assert client.get("/api/health").status_code == 200
        defs = _index_defs(postgres_database)
        assert any("uc_immutable_timestamptz" in indexdef for _name, indexdef in defs)
    finally:
        client_cm.close()

    message = demo.resource_types[0]
    demo.resource_types = [
        ResourceType(
            name=message.name,
            schema=message.schema,
            filterable_fields=tuple(
                FilterableField(path=field.path, type="string")
                if field.path == "sent_at"
                else field
                for field in message.filterable_fields
            ),
            schema_version=message.schema_version,
        )
    ]
    try:
        client_cm = _start_app(postgres_database)
        client = next(client_cm)
        try:
            assert client.get("/api/health").status_code == 200
            sent_defs = [
                indexdef
                for _name, indexdef in _index_defs(postgres_database)
                if "sent_at" in indexdef
            ]
            assert sent_defs
            assert all("uc_immutable_timestamptz" not in indexdef for indexdef in sent_defs)
            assert any("data ->> 'sent_at'" in indexdef for indexdef in sent_defs)
        finally:
            client_cm.close()
    finally:
        demo.resource_types = original_types


def test_start_stores_declared_schemas(postgres_database: str) -> None:
    reset_database(postgres_database)
    client_cm = _start_app(postgres_database)
    client = next(client_cm)
    try:
        assert client.get("/api/health").status_code == 200
        with psycopg.connect(postgres_database) as connection:
            rows = connection.execute(
                """
                SELECT connector_slug, resource_type, json_schema, filterable_fields
                FROM resource_schemas
                """
            ).fetchall()
        assert rows
        slug, resource_type, schema, fields = rows[0]
        assert slug == "demo"
        assert resource_type == "message"
        assert schema["type"] == "object"
        field_types = {item["type"] for item in fields}
        assert field_types == {"string", "number", "boolean", "datetime", "string list"}
    finally:
        client_cm.close()
