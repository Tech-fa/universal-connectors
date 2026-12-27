from __future__ import annotations

import os
import subprocess
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.types.json import Json
from sqlalchemy.exc import OperationalError

from app.db import configure_engine, dispose_engine, upgrade_to_head
from app.jobs import enqueue, handlers, worker
from conftest import (
    BACKEND_DIR,
    CONNECTORS_BIN,
    free_port,
    reset_database,
    settings_environ,
    stop_process,
    wait_for_http,
)

JOB_WAIT_SECONDS = 5.0
SCHEDULE_DELAY_SECONDS = 2.0
SLOW_JOB_SLEEP_SECONDS = 8.0


def start_serve(database_url: str) -> tuple[subprocess.Popen[str], int]:
    port = free_port()
    env = settings_environ()
    env["DATABASE_URL"] = database_url
    process = subprocess.Popen(
        [
            str(CONNECTORS_BIN),
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=BACKEND_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    wait_for_http(f"http://127.0.0.1:{port}/api/health")
    return process, port


def insert_job(
    database_url: str,
    *,
    job_type: str = "test",
    payload: dict[str, Any] | None = None,
    status: str = "queued",
    run_at: datetime | None = None,
) -> uuid.UUID:
    job_id = uuid.uuid4()
    when = run_at or datetime.now(timezone.utc)
    now = datetime.now(timezone.utc)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO jobs (
                id, type, payload, status, run_at, attempts, last_error, created_at, updated_at
            ) VALUES (
                %s, %s, %s, %s, %s, 0, NULL, %s, %s
            )
            """,
            (job_id, job_type, Json(payload or {}), status, when, now, now),
        )
        connection.commit()
    return job_id


def fetch_job(database_url: str, job_id: uuid.UUID) -> dict[str, Any]:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            """
            SELECT id, type, payload, status, run_at, attempts, last_error, created_at, updated_at
            FROM jobs
            WHERE id = %s
            """,
            (job_id,),
        ).fetchone()
    assert row is not None, f"job {job_id} was not found"
    return {
        "id": row[0],
        "type": row[1],
        "payload": row[2],
        "status": row[3],
        "run_at": row[4],
        "attempts": row[5],
        "last_error": row[6],
        "created_at": row[7],
        "updated_at": row[8],
    }


def wait_for_status(
    database_url: str,
    job_id: uuid.UUID,
    status: str,
    timeout: float = JOB_WAIT_SECONDS,
) -> dict[str, Any]:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fetch_job(database_url, job_id)
        if last["status"] == status:
            return last
        time.sleep(0.1)
    raise AssertionError(
        f"job {job_id} did not reach {status} within {timeout}s; last={last}"
    )


def child_pids(pid: int) -> list[int]:
    result = subprocess.run(
        ["pgrep", "-P", str(pid)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return []
    return [int(line) for line in result.stdout.splitlines() if line.strip()]


def test_worker_not_running_after_loop_dies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "requeue_interrupted_jobs", lambda: None)
    monkeypatch.setattr(worker, "_loop", lambda: None)
    worker.start_worker()
    try:
        assert worker._thread is not None
        worker._thread.join(timeout=5)
        assert worker.worker_running() is False
    finally:
        worker.stop_worker()


@pytest.fixture
def worker_database(postgres_database: str) -> Iterator[str]:
    reset_database(postgres_database)
    for name, value in settings_environ().items():
        os.environ.setdefault(name, value)
    configure_engine(postgres_database)
    upgrade_to_head()
    try:
        yield postgres_database
    finally:
        worker.stop_worker()
        dispose_engine()


def fail_once(monkeypatch: pytest.MonkeyPatch, name: str, *, after_call: bool = False) -> None:
    original = getattr(worker, name)
    failures = [OperationalError("statement", {}, Exception("connection lost"))]

    def flaky(*args: object, **kwargs: object) -> object:
        if failures and not after_call:
            raise failures.pop()
        result = original(*args, **kwargs)
        if failures and result is not None:
            raise failures.pop()
        return result

    monkeypatch.setattr(worker, name, flaky)


def test_outcome_saved_after_database_outage(
    worker_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_once(monkeypatch, "finish_job")
    job_id = enqueue("test").id
    worker.start_worker()
    job = wait_for_status(worker_database, job_id, "succeeded")
    assert job["attempts"] == 1


def test_job_lost_while_claiming_is_requeued(
    worker_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_once(monkeypatch, "claim_due_job", after_call=True)
    job_id = enqueue("test").id
    worker.start_worker()
    job = wait_for_status(worker_database, job_id, "succeeded")
    assert job["attempts"] == 2


def test_unsavable_outcome_marks_job_failed(
    worker_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def nul_error(_payload: dict[str, Any]) -> None:
        raise ValueError("bad\x00byte")

    monkeypatch.setitem(handlers._HANDLERS, "bad-result", lambda _payload: {"value": object()})
    monkeypatch.setitem(handlers._HANDLERS, "bad-error", nul_error)
    result_id = enqueue("bad-result").id
    error_id = enqueue("bad-error").id
    worker.start_worker()
    job = wait_for_status(worker_database, result_id, "failed")
    assert job["last_error"].startswith("could not save job result")
    assert wait_for_status(worker_database, error_id, "failed")["last_error"] == "badbyte"


def test_job_runs_in_process(postgres_database: str) -> None:
    reset_database(postgres_database)
    process, port = start_serve(postgres_database)
    try:
        job_id = insert_job(postgres_database, payload={"source": "ac-1"})
        job = wait_for_status(postgres_database, job_id, "succeeded")
        assert job["payload"].get("ran") is True
        assert job["attempts"] >= 1
        assert process.poll() is None
        assert child_pids(process.pid) == []
        health = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=5.0)
        assert health.status_code == 200
        assert health.json()["worker"] in {True, "ok"}
    finally:
        stop_process(process)


def test_restart_resumes_job(postgres_database: str) -> None:
    reset_database(postgres_database)
    process, _port = start_serve(postgres_database)
    job_id = insert_job(
        postgres_database,
        payload={"sleep": SLOW_JOB_SLEEP_SECONDS, "source": "ac-2"},
    )
    try:
        wait_for_status(postgres_database, job_id, "running")
        process.kill()
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            stop_process(process)

    leftover = fetch_job(postgres_database, job_id)
    assert leftover["status"] == "running"

    process, _port = start_serve(postgres_database)
    try:
        job = wait_for_status(
            postgres_database,
            job_id,
            "succeeded",
            timeout=SLOW_JOB_SLEEP_SECONDS + JOB_WAIT_SECONDS,
        )
        assert job["status"] == "succeeded"
        assert job["payload"].get("ran") is True
        assert job["status"] != "running"
    finally:
        stop_process(process)


def test_scheduled_job(postgres_database: str) -> None:
    reset_database(postgres_database)
    process, _port = start_serve(postgres_database)
    try:
        run_at = datetime.now(timezone.utc) + timedelta(seconds=SCHEDULE_DELAY_SECONDS)
        job_id = insert_job(
            postgres_database,
            payload={"source": "ac-3"},
            run_at=run_at,
        )
        time.sleep(0.6)
        early = fetch_job(postgres_database, job_id)
        assert early["status"] == "queued"
        assert datetime.now(timezone.utc) < run_at

        remaining = (run_at - datetime.now(timezone.utc)).total_seconds()
        if remaining > 0:
            time.sleep(remaining)
        job = wait_for_status(
            postgres_database,
            job_id,
            "succeeded",
            timeout=JOB_WAIT_SECONDS,
        )
        finished_at = datetime.now(timezone.utc)
        assert job["payload"].get("ran") is True
        assert finished_at <= run_at + timedelta(seconds=JOB_WAIT_SECONDS)
        stored_run_at = job["run_at"]
        if stored_run_at.tzinfo is None:
            stored_run_at = stored_run_at.replace(tzinfo=timezone.utc)
        assert stored_run_at <= finished_at
    finally:
        stop_process(process)
