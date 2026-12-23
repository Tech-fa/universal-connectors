from __future__ import annotations

import subprocess
from importlib.metadata import version

import httpx

from conftest import (
    BACKEND_DIR,
    CONNECTORS_BIN,
    TEST_MASTER_KEY,
    free_port,
    reset_database,
    settings_environ,
    start_postgres,
    stop_postgres,
    stop_process,
    wait_for_http,
)

HEALTH_PUBLIC_URL = "http://health-check.example:8123"
HEALTH_ADMIN_PASSWORD = "health-admin-password-uc32"


def start_serve(database_url: str, **overrides: str) -> tuple[subprocess.Popen[str], int]:
    port = free_port()
    env = settings_environ()
    env.update(
        {
            "DATABASE_URL": database_url,
            "PUBLIC_URL": HEALTH_PUBLIC_URL,
            "ADMIN_EMAIL": "health-admin@example.com",
            "ADMIN_PASSWORD": HEALTH_ADMIN_PASSWORD,
            **overrides,
        }
    )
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


def assert_no_configuration_values(body: str, database_url: str) -> None:
    forbidden = (
        database_url,
        "DATABASE_URL",
        TEST_MASTER_KEY,
        "MASTER_KEYS",
        HEALTH_PUBLIC_URL,
        "PUBLIC_URL",
        HEALTH_ADMIN_PASSWORD,
        "password",
    )
    lowered = body.lower()
    for value in forbidden:
        assert value.lower() not in lowered


def database_reported_unreachable(value: object) -> bool:
    return value is False or value == "error"


def test_health_unauthenticated(postgres_database: str) -> None:
    reset_database(postgres_database)
    process, port = start_serve(postgres_database)
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=5.0)
        assert response.status_code == 200
        payload = response.json()
        assert set(payload) >= {"status", "version", "database", "worker"}
        assert payload["status"] == "ok"
        assert payload["version"] == version("universal-connectors")
        assert payload["database"] in {True, "ok"}
        assert payload["worker"] in {True, "ok"}
        assert_no_configuration_values(response.text, postgres_database)
    finally:
        stop_process(process)


def test_health_worker_running(postgres_database: str) -> None:
    reset_database(postgres_database)
    process, port = start_serve(postgres_database)
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=5.0)
        assert response.status_code == 200
        payload = response.json()
        assert payload["worker"] in {True, "ok"}
        assert_no_configuration_values(response.text, postgres_database)
    finally:
        stop_process(process)


def test_health_database_down() -> None:
    name, database_url, _port = start_postgres()
    process: subprocess.Popen[str] | None = None
    try:
        reset_database(database_url)
        process, port = start_serve(database_url)
        stop_postgres(name)
        name = ""
        response = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=10.0)
        payload = response.json()
        assert database_reported_unreachable(payload["database"])
        assert payload["status"] != "ok"
        assert_no_configuration_values(response.text, database_url)
    finally:
        if process is not None:
            stop_process(process)
        if name:
            stop_postgres(name)
