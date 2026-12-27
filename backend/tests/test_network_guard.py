from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import Iterator

import httpx
import psycopg
import pytest

from conftest import BLOCKED_CALLS, fail_on_blocked_calls, free_port

BLOCKED = "Network guard"
# TEST-NET-3: reserved for documentation, so nothing answers if the guard breaks.
OUTSIDE_IP = "203.0.113.1"


@pytest.fixture(autouse=True)
def expect_blocked_calls(no_blocked_calls: None) -> Iterator[None]:
    """These tests trigger the guard on purpose, so forget the calls before it checks."""
    yield
    BLOCKED_CALLS.clear()


def test_outside_call_blocked() -> None:
    with pytest.raises(pytest.fail.Exception, match="gmail.googleapis.com"):
        httpx.get("https://gmail.googleapis.com/gmail/v1/users/me/profile", timeout=5.0)


def test_outside_call_blocked_when_the_code_hides_errors() -> None:
    def swallow_errors() -> None:
        try:
            httpx.get("https://gmail.googleapis.com/", timeout=5.0)
        except Exception:
            pass

    with pytest.raises(pytest.fail.Exception, match=BLOCKED):
        swallow_errors()


def test_outside_async_call_blocked() -> None:
    async def call() -> None:
        async with httpx.AsyncClient() as client:
            await client.get("https://gmail.googleapis.com/", timeout=5.0)

    with pytest.raises(pytest.fail.Exception, match=BLOCKED):
        asyncio.run(call())


def test_outside_call_in_a_thread_fails_the_test() -> None:
    def call() -> None:
        with pytest.raises(pytest.fail.Exception, match=BLOCKED):
            httpx.get("https://gmail.googleapis.com/", timeout=5.0)

    thread = threading.Thread(target=call)
    thread.start()
    thread.join()
    with pytest.raises(pytest.fail.Exception, match="gmail.googleapis.com"):
        fail_on_blocked_calls()
    fail_on_blocked_calls()  # reported once, so the next test starts clean


def test_outside_address_blocked() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        with pytest.raises(pytest.fail.Exception, match=BLOCKED):
            sock.connect((OUTSIDE_IP, 443))
        with pytest.raises(pytest.fail.Exception, match=BLOCKED):
            sock.connect_ex((OUTSIDE_IP, 443))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        with pytest.raises(pytest.fail.Exception, match=BLOCKED):
            sock.sendto(b"x", (OUTSIDE_IP, 53))


def test_outside_database_blocked() -> None:
    # libpq opens its own sockets, so the guard has to check psycopg separately.
    with pytest.raises(pytest.fail.Exception, match=BLOCKED):
        psycopg.connect(f"postgresql://connectors@{OUTSIDE_IP}/connectors", connect_timeout=1)


def test_localhost_and_test_database_allowed(postgres_database: str) -> None:
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        socket.create_connection(("localhost", port), timeout=5).close()
    with psycopg.connect(postgres_database) as connection:
        assert connection.execute("SELECT 1").fetchone() == (1,)
