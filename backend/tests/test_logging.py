from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from key_auth import KeyApi, bearer, running_key_api

from app.logging import JsonFormatter, RedactionFilter

REQUIRED_FIELDS = {"time", "level", "message", "request_id", "integration_id", "job_id"}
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


def _parse_lines(lines: list[str]) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    for line in lines:
        payload = json.loads(line)
        assert isinstance(payload, dict)
        assert REQUIRED_FIELDS <= set(payload)
        parsed.append(payload)
    return parsed


def _wait_for_job(database_url: str, job_id: str) -> dict[str, Any]:
    deadline = time.time() + JOB_WAIT_SECONDS
    last: dict[str, Any] | None = None
    while time.time() < deadline:
        with psycopg.connect(database_url) as connection:
            row = connection.execute(
                "SELECT id, status, payload FROM jobs WHERE id = %s",
                (UUID(job_id),),
            ).fetchone()
        if row is not None:
            last = {"id": row[0], "status": row[1], "payload": row[2]}
            if last["status"] in {"succeeded", "failed"}:
                return last
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish; last={last}")


def test_context_ids(api: KeyApi) -> None:
    capture = JsonCapture()
    root = logging.getLogger()
    root.addHandler(capture)
    try:
        integration_id = api.create_integration("demo")
        key = api.create_key("all", ("read",))
        request_id = "req-uc45-context"
        capture.lines.clear()
        response = api.anonymous.get(
            f"/demo-integration/{integration_id}/start-job",
            headers={**bearer(key), "X-Request-Id": request_id},
        )
        assert response.status_code == 200, response.text
        job_id = response.json()["job_id"]
        job = _wait_for_job(api.database_url, job_id)
        assert job["status"] == "succeeded"
        time.sleep(0.2)
        lines = list(capture.lines)
    finally:
        root.removeHandler(capture)

    assert lines, "the request and the job must write log lines"
    parsed = _parse_lines(lines)
    assert len(parsed) == len(lines)

    request_lines = [line for line in parsed if line["request_id"] == request_id]
    assert request_lines, parsed
    for line in request_lines:
        assert line["integration_id"] == integration_id

    job_lines = [line for line in parsed if line["job_id"] == job_id]
    assert job_lines, parsed
    for line in job_lines:
        assert line["request_id"] == request_id
        assert line["integration_id"] == integration_id
        assert line["job_id"] == job_id
