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


def test_migrate_on_start(postgres_database: str) -> None:
    reset_database(postgres_database)
    assert alembic_versions(postgres_database) == []

    process, _port = start_serve(postgres_database)
    try:
        head = alembic_head()
        assert alembic_versions(postgres_database) == [head]
    finally:
        stop_process(process)

    process, _port = start_serve(postgres_database)
    try:
        head = alembic_head()
        assert alembic_versions(postgres_database) == [head]
    finally:
        stop_process(process)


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
