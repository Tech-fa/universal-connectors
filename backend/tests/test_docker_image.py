from __future__ import annotations

import os
import subprocess
import time
import uuid

import httpx

from conftest import (
    REPO_ROOT,
    TEST_MASTER_KEY,
    free_port,
    start_postgres,
    stop_postgres,
)

IMAGE_TAG = "universal-connectors:uc-30-test"


def bridge_address(container: str) -> str:
    # The published Postgres port is bound to the host loopback, which other
    # containers cannot reach on Linux. The bridge address works everywhere.
    return subprocess.check_output(
        [
            "docker",
            "inspect",
            "-f",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
            container,
        ],
        text=True,
    ).strip()


def test_image_serves_app() -> None:
    build = subprocess.run(
        ["docker", "build", "-t", IMAGE_TAG, str(REPO_ROOT)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, build.stdout + build.stderr

    postgres_name, _url, _port = start_postgres()
    try:
        assert_image_serves(bridge_address(postgres_name))
    finally:
        stop_postgres(postgres_name)


def assert_image_serves(database_host: str) -> None:
    host_port = free_port()
    container_name = f"uc-30-{uuid.uuid4().hex[:8]}"
    run_cmd = [
        "docker",
        "run",
        "-d",
        "--name",
        container_name,
        "-p",
        f"{host_port}:8000",
        "-e",
        f"DATABASE_URL=postgresql://connectors@{database_host}:5432/connectors",
        "-e",
        f"MASTER_KEYS={TEST_MASTER_KEY}",
        "-e",
        "PUBLIC_URL=http://127.0.0.1:8000",
    ]
    workspace = os.environ.get("TRUN_WORKSPACE")
    if workspace:
        run_cmd.extend(["--label", f"trun.workspace={workspace}"])
    run_cmd.append(IMAGE_TAG)

    started = subprocess.run(run_cmd, capture_output=True, text=True)
    assert started.returncode == 0, started.stdout + started.stderr

    try:
        deadline = time.time() + 30
        last_error = "no response"
        root_ok = False
        docs_ok = False
        while time.time() < deadline:
            try:
                root = httpx.get(f"http://127.0.0.1:{host_port}/", timeout=2.0)
                docs = httpx.get(f"http://127.0.0.1:{host_port}/docs", timeout=2.0)
                root_ok = root.status_code == 200
                docs_ok = docs.status_code == 200
                if root_ok and docs_ok:
                    break
                last_error = f"/ -> {root.status_code}, /docs -> {docs.status_code}"
            except Exception as exc:  # noqa: BLE001 - retry until the container is up
                last_error = str(exc)
            time.sleep(0.5)
        if not (root_ok and docs_ok):
            logs = subprocess.run(
                ["docker", "logs", container_name], capture_output=True, text=True
            )
            raise AssertionError(
                f"container did not serve / and /docs within 30s: {last_error}\n"
                f"{logs.stdout}{logs.stderr}"
            )
    finally:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, text=True)
