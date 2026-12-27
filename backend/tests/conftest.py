from __future__ import annotations

import base64
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
STATIC_INDEX = BACKEND_DIR / "app" / "static" / "index.html"
CONNECTORS_BIN = Path(sys.executable).parent / "connectors"
TEST_MASTER_KEY = base64.standard_b64encode(bytes(range(32))).decode("ascii")
TEST_DATABASE_URL = "postgresql://connectors@127.0.0.1:5432/connectors"
TEST_ADMIN_EMAIL = "admin@example.com"
TEST_ADMIN_PASSWORD = "test-admin-password"
# Hosts the network guard blocked during the current test.
BLOCKED_CALLS: list[str] = []


def settings_environ(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env.update(
        {
            "DATABASE_URL": TEST_DATABASE_URL,
            "MASTER_KEYS": TEST_MASTER_KEY,
            "PUBLIC_URL": "http://127.0.0.1:8000",
            "PORT": env.get("PORT", "8000"),
            "LOG_LEVEL": env.get("LOG_LEVEL", "INFO"),
        }
    )
    return env


def workspace_labels() -> list[str]:
    workspace = os.environ.get("TRUN_WORKSPACE")
    if workspace:
        return ["--label", f"trun.workspace={workspace}"]
    return []


def start_local_postgres(bin_dir: Path) -> tuple[str, str, int]:
    """Run a throwaway server from local binaries, for machines without Docker."""
    version = subprocess.check_output([str(bin_dir / "postgres"), "--version"], text=True)
    major = re.search(r"\d+", version)
    if major is None or int(major.group()) < 16:
        raise RuntimeError(f"TEST_POSTGRES_BIN needs Postgres 16 or later, found: {version}")
    port = free_port()
    root = Path(tempfile.mkdtemp(prefix="uc-pg-"))
    data = root / "data"
    options = f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories="
    commands = [
        [str(bin_dir / "initdb"), "-D", str(data), "-U", "connectors", "-A", "trust"],
        [str(bin_dir / "pg_ctl"), "-D", str(data), "-w", "-l", str(root / "log"), "-o", options, "start"],
    ]
    try:
        for command in commands:
            # A file, not a pipe: the server inherits it and would hold a pipe open.
            with (root / "setup.log").open("a") as log:
                result = subprocess.run(command, stdout=log, stderr=log)
            if result.returncode != 0:
                raise RuntimeError("".join(p.read_text() for p in root.glob("*log")))
        with psycopg.connect(
            f"postgresql://connectors@127.0.0.1:{port}/postgres", autocommit=True
        ) as connection:
            connection.execute("CREATE DATABASE connectors")
    except Exception:
        stop_postgres(str(root))
        raise
    return str(root), f"postgresql://connectors@127.0.0.1:{port}/connectors", port


def start_postgres() -> tuple[str, str, int]:
    local_bin = os.environ.get("TEST_POSTGRES_BIN")
    if local_bin:
        return start_local_postgres(Path(local_bin))
    port = free_port()
    name = f"uc-32-pg-{uuid.uuid4().hex[:8]}"
    command = [
        "docker",
        "run",
        "-d",
        "--name",
        name,
        *workspace_labels(),
        "-e",
        "POSTGRES_USER=connectors",
        "-e",
        "POSTGRES_DB=connectors",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        "-p",
        f"127.0.0.1:{port}:5432",
        "postgres:16",
    ]
    started = subprocess.run(command, capture_output=True, text=True)
    if started.returncode != 0:
        raise RuntimeError(started.stdout + started.stderr)
    url = f"postgresql://connectors@127.0.0.1:{port}/connectors"
    deadline = time.time() + 30
    last_error = "postgres did not become ready"
    while time.time() < deadline:
        ready = subprocess.run(
            ["docker", "exec", name, "pg_isready", "-U", "connectors", "-d", "connectors"],
            capture_output=True,
            text=True,
        )
        if ready.returncode == 0:
            try:
                with psycopg.connect(url, connect_timeout=2) as connection:
                    connection.execute("SELECT 1")
                return name, url, port
            except Exception as exc:  # noqa: BLE001 - retry until Postgres accepts queries
                last_error = str(exc)
        else:
            last_error = ready.stdout + ready.stderr
        time.sleep(0.3)
    stop_postgres(name)
    raise RuntimeError(f"Postgres did not start: {last_error}")


def stop_postgres(name: str) -> None:
    local_bin = os.environ.get("TEST_POSTGRES_BIN")
    if local_bin:
        subprocess.run(
            [str(Path(local_bin) / "pg_ctl"), "-D", str(Path(name) / "data"), "-m", "fast", "stop"],
            capture_output=True,
            text=True,
        )
        shutil.rmtree(name, ignore_errors=True)
        return
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)


def reset_database(database_url: str) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute("DROP SCHEMA public CASCADE")
        connection.execute("CREATE SCHEMA public")
        connection.commit()


def alembic_versions(database_url: str) -> list[str]:
    with psycopg.connect(database_url) as connection:
        exists = connection.execute(
            "SELECT to_regclass('public.alembic_version')"
        ).fetchone()
        if exists is None or exists[0] is None:
            return []
        rows = connection.execute("SELECT version_num FROM alembic_version").fetchall()
        return [row[0] for row in rows]


def stop_process(process: subprocess.Popen[str]) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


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


def allowed_host(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host is None or host in ("", "localhost"):
        return True
    configured = os.environ.get("TEST_DATABASE_URL")
    if configured and host == make_url(configured).host:
        return True
    try:
        address = ipaddress.ip_address(str(host))
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def check_host(host: object) -> None:
    # pytest.fail raises a BaseException, so "except Exception" in the code
    # under test cannot hide the blocked call.
    if not allowed_host(host):
        BLOCKED_CALLS.append(repr(host))
        pytest.fail(f"Network guard: a test tried to reach {host!r}. Mock the call instead.")


def fail_on_blocked_calls() -> None:
    hosts = ", ".join(BLOCKED_CALLS)
    BLOCKED_CALLS.clear()
    if hosts:
        pytest.fail(f"Network guard: this test tried to reach {hosts}. Mock the call instead.")


def check_address(address: object) -> None:
    # Unix socket addresses are plain strings or bytes and stay on this machine.
    if isinstance(address, tuple):
        check_host(address[0])


def check_conninfo(conninfo: str, params: dict[str, Any]) -> None:
    names = {"host", "hostaddr"}
    parsed = conninfo_to_dict(conninfo, **{k: v for k, v in params.items() if k in names})
    for name, variable in (("host", "PGHOST"), ("hostaddr", "PGHOSTADDR")):
        for host in str(parsed.get(name) or os.environ.get(variable, "")).split(","):
            if not host.startswith("/"):
                check_host(host)


@pytest.fixture(scope="session", autouse=True)
def network_guard() -> Iterator[None]:
    """Fail any test that connects to a host other than localhost or the test database.

    It covers this process. Programs a test starts, such as npm, are not covered.
    """
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_sendto = socket.socket.sendto
    real_psycopg_connect = psycopg.Connection.connect
    real_psycopg_async_connect = psycopg.AsyncConnection.connect

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        check_host(host)
        return real_getaddrinfo(host, *args, **kwargs)

    def connect(sock: socket.socket, address: Any) -> None:
        check_address(address)
        real_connect(sock, address)

    def connect_ex(sock: socket.socket, address: Any) -> int:
        check_address(address)
        return real_connect_ex(sock, address)

    def sendto(sock: socket.socket, data: Any, *args: Any) -> int:
        check_address(args[-1])
        return real_sendto(sock, data, *args)

    def psycopg_connect(conninfo: str = "", **kwargs: Any) -> Any:
        check_conninfo(conninfo, kwargs)
        return real_psycopg_connect(conninfo, **kwargs)

    async def psycopg_async_connect(conninfo: str = "", **kwargs: Any) -> Any:
        check_conninfo(conninfo, kwargs)
        return await real_psycopg_async_connect(conninfo, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        # A proxy on localhost would carry outside calls past the guard.
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            patch.delenv(name, raising=False)
            patch.delenv(name.lower(), raising=False)
        patch.setenv("NO_PROXY", "*")
        patch.setenv("no_proxy", "*")
        patch.setattr(socket, "getaddrinfo", getaddrinfo)
        patch.setattr(socket.socket, "connect", connect)
        patch.setattr(socket.socket, "connect_ex", connect_ex)
        patch.setattr(socket.socket, "sendto", sendto)
        patch.setattr(psycopg, "connect", psycopg_connect)
        patch.setattr(psycopg.Connection, "connect", psycopg_connect)
        patch.setattr(psycopg.AsyncConnection, "connect", psycopg_async_connect)
        yield


@pytest.fixture(autouse=True)
def no_blocked_calls(network_guard: None) -> Iterator[None]:
    """Fail the test even when the guard's error never reached it.

    That happens when the call ran in another thread, such as the job worker.
    """
    yield
    fail_on_blocked_calls()


@pytest.fixture(scope="session", autouse=True)
def postgres_database(network_guard: None) -> Iterator[str]:
    global TEST_DATABASE_URL
    provided = os.environ.get("TEST_DATABASE_URL")
    if provided:
        # Tests drop every table in it, so it must be a throwaway database.
        TEST_DATABASE_URL = provided
        os.environ["DATABASE_URL"] = provided
        yield provided
        return
    name, url, _port = start_postgres()
    TEST_DATABASE_URL = url
    os.environ["DATABASE_URL"] = url
    try:
        yield url
    finally:
        stop_postgres(name)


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
        stop_process(process)


def admin_environ(base: dict[str, str] | None = None) -> dict[str, str]:
    env = settings_environ(base)
    env["ADMIN_EMAIL"] = TEST_ADMIN_EMAIL
    env["ADMIN_PASSWORD"] = TEST_ADMIN_PASSWORD
    return env


def sign_in(client: TestClient) -> str:
    response = client.post(
        "/api/auth/sign-in",
        json={"email": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text
    token: str = response.json()["csrf_token"]
    assert token
    return token
