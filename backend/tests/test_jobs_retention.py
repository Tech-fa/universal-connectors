from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from key_auth import KeyApi, running_key_api

JOB_TYPES = ("demo.sync", "demo.backfill", "demo.renew")


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def insert_job(api: KeyApi, status: str, when: datetime) -> uuid.UUID:
    job_id = uuid.uuid4()
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "INSERT INTO jobs (id, type, payload, status, run_at, attempts, created_at, updated_at)"
            " VALUES (%s, 'demo.sync', '{}', %s, %s, 1, %s, %s)",
            (job_id, status, when, when, when),
        )
    return job_id


def insert_run(
    api: KeyApi,
    integration_id: str,
    job_type: str,
    status: str,
    when: datetime,
    job_id: uuid.UUID | None = None,
) -> uuid.UUID:
    run_id = uuid.uuid4()
    ended_at = when if status in {"succeeded", "failed"} else None
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "INSERT INTO sync_runs (id, integration_id, job_type, resource, mode, status, attempt, ended_at,"
            " records_added, records_updated, records_deleted, job_id, created_at)"
            " VALUES (%s, %s, %s, 'message', 'incremental', %s, 1, %s, 0, 0, 0, %s, %s)",
            (run_id, integration_id, job_type, status, ended_at, job_id, when),
        )
    return run_id


def ids(api: KeyApi, table: str) -> set[uuid.UUID]:
    with psycopg.connect(api.database_url) as connection:
        return {row[0] for row in connection.execute(f"SELECT id FROM {table}").fetchall()}


def retention_jobs(api: KeyApi, status: str) -> list[datetime]:
    with psycopg.connect(api.database_url) as connection:
        rows = connection.execute(
            "SELECT run_at FROM jobs WHERE type = 'jobs.retention' AND status = %s", (status,)
        ).fetchall()
    return [row[0] for row in rows]


def test_old_finished_rows_are_removed(api: KeyApi) -> None:
    from app.db import get_session_factory
    from app.jobs import stop_worker
    from app.jobs.connector_jobs import _last_finished_run, recover_connector_runs
    from app.jobs.retention import run_retention_job

    integration_id = api.create_integration("demo")
    other_id = api.create_integration("demo")
    stop_worker()
    with psycopg.connect(api.database_url) as connection:
        connection.execute("DELETE FROM sync_runs")
        connection.execute("DELETE FROM jobs")

    now = datetime.now(timezone.utc)

    def ago(days: int) -> datetime:
        return now - timedelta(days=days)

    def last_finished() -> list[uuid.UUID | None]:
        found: list[uuid.UUID | None] = []
        with get_session_factory()() as session:
            for owner in (integration_id, other_id):
                for job_type in JOB_TYPES:
                    run = _last_finished_run(session, uuid.UUID(owner), job_type)
                    found.append(None if run is None else run.id)
        return found

    live_job = insert_job(api, "queued", ago(20))
    kept_jobs = {
        live_job,
        insert_job(api, "running", ago(20)),
        insert_job(api, "succeeded", ago(6)),
        insert_job(api, "failed", ago(6)),
    }
    for status in ("succeeded", "failed"):
        insert_job(api, status, ago(8))

    # Newer runs exist, so only the runs from the last 7 days stay.
    insert_run(api, integration_id, "demo.sync", "succeeded", ago(12))
    insert_run(api, integration_id, "demo.sync", "failed", ago(8))
    kept_runs = {
        insert_run(api, integration_id, "demo.sync", "failed", ago(6)),
        insert_run(api, integration_id, "demo.sync", "succeeded", ago(1)),
    }
    # Every run is old: the latest of the job type stays.
    insert_run(api, integration_id, "demo.backfill", "failed", ago(11))
    kept_runs.add(insert_run(api, integration_id, "demo.backfill", "succeeded", ago(10)))
    # An active run is never removed, and the latest finished one stays beside it.
    insert_run(api, integration_id, "demo.renew", "succeeded", ago(30))
    kept_runs.add(insert_run(api, integration_id, "demo.renew", "succeeded", ago(25)))
    kept_runs.add(insert_run(api, integration_id, "demo.renew", "queued", ago(20), live_job))
    # Another integration has its own latest run.
    kept_runs.add(insert_run(api, other_id, "demo.sync", "succeeded", ago(40)))

    before = last_finished()
    assert run_retention_job({}) == {"deleted_runs": 4, "deleted_jobs": 2}
    assert ids(api, "sync_runs") == kept_runs
    assert kept_jobs < ids(api, "jobs")  # and the clean-up of the next day
    assert last_finished() == before

    # Recovery finds nothing to retry: no older failure became the latest run.
    recover_connector_runs()
    assert ids(api, "sync_runs") == kept_runs

    assert run_retention_job({}) == {"deleted_runs": 0, "deleted_jobs": 0}
    assert len(retention_jobs(api, "queued")) == 1


def test_runs_on_start_and_then_daily(api: KeyApi) -> None:
    from app.jobs.retention import start_retention

    deadline = time.time() + 8
    while not retention_jobs(api, "succeeded"):
        assert time.time() < deadline, "the clean-up did not run after the start"
        time.sleep(0.05)

    start_retention()  # a restart does not queue a second one
    [following] = retention_jobs(api, "queued")
    assert timedelta(hours=23) < following - datetime.now(timezone.utc) <= timedelta(days=1)
