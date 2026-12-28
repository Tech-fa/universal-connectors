from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api

from app.jobs.handlers import register_handler
from app.logging import JsonFormatter, RedactionFilter
from app.vault import decrypt_secret
from conftest import TEST_ADMIN_PASSWORD

SECRET = "uc45-integration-secret-do-not-leak"
COOKIE = "uc45-cookie-value-do-not-leak"
JOB_TYPE = "uc45.fail"
JOB_WAIT_SECONDS = 5.0


class JsonCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.setFormatter(JsonFormatter())
        self.addFilter(RedactionFilter())

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace") + value.hex()
    return str(value)


def _table_dump(database_url: str) -> str:
    chunks: list[str] = []
    with psycopg.connect(database_url) as connection:
        tables = connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
        for (table,) in tables:
            rows = connection.execute(f'SELECT * FROM "{table}"').fetchall()
            chunks.append(table)
            for row in rows:
                for value in row:
                    chunks.append(_cell_text(value))
    return "\n".join(chunks)


def _save_secret(api: KeyApi) -> str:
    response = api.admin.post(
        "/api/integrations",
        json={"connector_slug": "demo", "settings": {**DEMO_SETTINGS, "api_token": SECRET}},
        headers=api.csrf,
    )
    assert response.status_code == 200, response.text
    integration_id: str = response.json()["id"]
    return integration_id


def _failing_job(payload: dict[str, Any]) -> dict[str, Any]:
    secret = decrypt_secret(UUID(payload["integration_id"]), "api_token")
    logging.getLogger("uc45").error("job used secret %s", secret)
    raise RuntimeError(f"job failed with {secret}")


def _wait_for_job(database_url: str, job_id: UUID) -> dict[str, Any]:
    deadline = time.time() + JOB_WAIT_SECONDS
    last: dict[str, Any] | None = None
    while time.time() < deadline:
        with psycopg.connect(database_url) as connection:
            row = connection.execute(
                "SELECT id, status, payload, last_error FROM jobs WHERE id = %s",
                (job_id,),
            ).fetchone()
        if row is not None:
            last = {"id": row[0], "status": row[1], "payload": row[2], "last_error": row[3]}
            if last["status"] in {"succeeded", "failed"}:
                return last
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish; last={last}")


def test_no_secret_anywhere(api: KeyApi) -> None:
    from app.jobs.queue import enqueue

    capture = JsonCapture()
    root = logging.getLogger()
    root.addHandler(capture)
    register_handler(JOB_TYPE, _failing_job)
    try:
        integration_id = _save_secret(api)
        key = api.create_key("all", ("read",))
        authorization = f"Bearer {key['key']}"
        client = TestClient(api.admin.app, raise_server_exceptions=False)
        response = client.get(
            f"/demo-integration/{integration_id}/leak",
            headers={
                "Authorization": authorization,
                "X-API-Key": key["key"],
                "Cookie": f"session={COOKIE}",
            },
        )
        assert response.status_code == 400, response.text
        job = enqueue(JOB_TYPE, {"integration_id": integration_id})
        finished = _wait_for_job(api.database_url, job.id)
        assert finished["status"] == "failed"
        time.sleep(0.2)
        logs = "\n".join(capture.lines)
        job_row = _cell_text(finished)
    finally:
        root.removeHandler(capture)

    haystacks = {
        "logs": logs,
        "error": response.text,
        "job": job_row,
    }
    for name, text in haystacks.items():
        assert SECRET not in text, f"{name} contained the integration secret"
        assert authorization not in text, f"{name} contained the Authorization value"
        assert key["key"] not in text, f"{name} contained the API key"
        assert COOKIE not in text, f"{name} contained the Cookie value"
    assert "[redacted]" in response.text
    assert finished["last_error"] is not None
    assert SECRET not in finished["last_error"]
    assert "[redacted]" in finished["last_error"]

    refused = api.anonymous.get("/api/connectors")
    assert refused.status_code == 401, refused.text
    assert refused.json()["error"]["hint"] == (
        "Send a valid API key as 'Authorization: Bearer <key>' or in the X-API-Key header."
    )


def test_unquoted_authorization_header_is_redacted() -> None:
    from app.logging import bind_request, clear_context, redact_text, remember_header

    line = "Authorization: Bearer super-secret-token"
    assert "super-secret-token" not in redact_text(line)
    assert redact_text(line) == "Authorization: [redacted]"

    bind_request("req-unquoted")
    try:
        remember_header("authorization", "Bearer super-secret-token")
        assert redact_text(line) == "Authorization: [redacted]"
        assert redact_text(line, headers=False) == "Authorization: [redacted]"
    finally:
        clear_context()


def test_keys_and_passwords(api: KeyApi) -> None:
    capture = JsonCapture()
    root = logging.getLogger()
    root.addHandler(capture)
    try:
        created = api.create_key("all", ("read", "manage"))
        full_key = created["key"]
        prefix = created["prefix"]
        key_hash = hashlib.sha256(full_key.encode("utf-8")).hexdigest()

        listed = api.admin.get("/api/keys")
        detail = api.admin.get(f"/api/keys/{created['id']}")
        session = api.admin.get("/api/auth/session")
        signed_in = api.anonymous.post(
            "/api/auth/sign-in",
            json={"email": "admin@example.com", "password": TEST_ADMIN_PASSWORD},
        )
        used = api.anonymous.get("/api/connectors", headers=bearer(created))
        assert listed.status_code == 200, listed.text
        assert detail.status_code == 200, detail.text
        assert session.status_code == 200, session.text
        assert signed_in.status_code == 200, signed_in.text
        assert used.status_code == 200, used.text
        time.sleep(0.2)
        logs = "\n".join(capture.lines)
    finally:
        root.removeHandler(capture)

    tables = _table_dump(api.database_url)
    later = "\n".join((listed.text, detail.text, session.text, signed_in.text, used.text, logs, tables))

    assert full_key not in later
    assert TEST_ADMIN_PASSWORD not in later
    assert prefix in tables
    assert prefix in listed.text
    assert key_hash in tables
    assert "$argon2" in tables
    with psycopg.connect(api.database_url) as connection:
        stored_hash = connection.execute("SELECT password_hash FROM users").fetchone()
    assert stored_hash is not None
    assert stored_hash[0].startswith("$argon2")
    assert TEST_ADMIN_PASSWORD not in stored_hash[0]
