from __future__ import annotations

import subprocess
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from conftest import (
    BACKEND_DIR,
    CONNECTORS_BIN,
    alembic_versions,
    free_port,
    reset_database,
    settings_environ,
    stop_process,
    wait_for_http,
)


def alembic_head() -> str:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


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
    wait_for_http(f"http://127.0.0.1:{port}/")
    return process, port


def stop_and_read_log(process: subprocess.Popen[str]) -> str:
    stop_process(process)
    assert process.stdout is not None
    return process.stdout.read()


def test_migrate_on_start(postgres_database: str) -> None:
    reset_database(postgres_database)
    assert alembic_versions(postgres_database) == []

    process, _port = start_serve(postgres_database)
    try:
        head = alembic_head()
        assert alembic_versions(postgres_database) == [head]
    finally:
        first_log = stop_and_read_log(process)
    assert "Running upgrade" in first_log
    # Migrating must not silence the server's own logs.
    assert "Application startup complete" in first_log
    assert "GET / HTTP" in first_log

    process, _port = start_serve(postgres_database)
    try:
        head = alembic_head()
        assert alembic_versions(postgres_database) == [head]
    finally:
        second_log = stop_and_read_log(process)
    assert "Application startup complete" in second_log
    assert "Running upgrade" not in second_log


def test_serve_reports_unreachable_database() -> None:
    env = settings_environ()
    password = "unreachable-password-uc32"
    env["DATABASE_URL"] = f"postgresql://connectors:{password}@127.0.0.1:{free_port()}/connectors"
    result = subprocess.run(
        [str(CONNECTORS_BIN), "serve", "--host", "127.0.0.1", "--port", str(free_port())],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "Application startup failed" in output
    assert "connection failed" in output
    assert password not in output


def test_migrate_command(postgres_database: str) -> None:
    reset_database(postgres_database)
    assert alembic_versions(postgres_database) == []

    env = settings_environ()
    env["DATABASE_URL"] = postgres_database
    result = subprocess.run(
        [str(CONNECTORS_BIN), "migrate"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    head = alembic_head()
    assert alembic_versions(postgres_database) == [head]
