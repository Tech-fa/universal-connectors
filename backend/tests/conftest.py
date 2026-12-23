from __future__ import annotations

import base64
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
STATIC_INDEX = BACKEND_DIR / "app" / "static" / "index.html"
CONNECTORS_BIN = Path(sys.executable).parent / "connectors"
TEST_MASTER_KEY = base64.standard_b64encode(bytes(range(32))).decode("ascii")


def settings_environ(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env.update(
        {
            "DATABASE_URL": "postgresql://connectors@localhost:5432/connectors",
            "MASTER_KEYS": TEST_MASTER_KEY,
            "PUBLIC_URL": "http://127.0.0.1:8000",
            "PORT": env.get("PORT", "8000"),
            "LOG_LEVEL": env.get("LOG_LEVEL", "INFO"),
        }
    )
    return env


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_http(url: str, timeout: float = 20.0) -> httpx.Response:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            response = httpx.get(url, timeout=1.0)
            if response.status_code < 500:
                return response
        except Exception as exc:  # noqa: BLE001 - retry until the process is up
            last_error = exc
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {url}: {last_error}")


def listening_ports(pid: int) -> set[int]:
    output = subprocess.check_output(
        ["lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN"],
        text=True,
    )
    ports: set[int] = set()
    for line in output.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 9:
            continue
        address = parts[8]
        if ":" not in address:
            continue
        ports.add(int(address.rsplit(":", 1)[1]))
    return ports


@pytest.fixture(scope="session")
def frontend_build() -> Path:
    subprocess.run(["npm", "run", "build"], cwd=FRONTEND_DIR, check=True)
    assert STATIC_INDEX.is_file(), "npm run build must write backend/app/static/index.html"
    return STATIC_INDEX


@pytest.fixture
def serve_process(frontend_build: Path) -> Iterator[tuple[subprocess.Popen[str], int]]:
    port = free_port()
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
        env=settings_environ(),
    )
    try:
        wait_for_http(f"http://127.0.0.1:{port}/")
        yield process, port
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
