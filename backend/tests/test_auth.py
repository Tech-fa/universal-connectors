from __future__ import annotations

import os
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import TEST_MASTER_KEY, reset_database, settings_environ

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "bootstrap-admin-password"
SETUP_EMAIL = "setup-admin@example.com"
SETUP_PASSWORD = "setup-admin-password"
HTTPS_PUBLIC_URL = "https://connectors.example"


def _cookie_attrs(header: str) -> list[str]:
    return [part.strip().lower() for part in header.split(";")[1:]]


def _session_set_cookie(response: Any) -> str:
    headers: list[str] = response.headers.get_list("set-cookie")
    matches = [header for header in headers if header.lower().startswith("uc_session=")]
    assert matches, f"expected uc_session Set-Cookie, got {headers}"
    return matches[0]


def _users(database_url: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as connection:
        exists = connection.execute("SELECT to_regclass('public.users')").fetchone()
        if exists is None or exists[0] is None:
            return []
        return connection.execute(
            "SELECT email, password_hash FROM users ORDER BY email"
        ).fetchall()


def _user_count(database_url: str) -> int:
    return len(_users(database_url))


@pytest.fixture
def auth_env(postgres_database: str) -> Iterator[dict[str, str]]:
    reset_database(postgres_database)
    env = settings_environ()
    env["DATABASE_URL"] = postgres_database
    env.pop("ADMIN_EMAIL", None)
    env.pop("ADMIN_PASSWORD", None)
    previous = {key: os.environ.get(key) for key in list(env) + ["ADMIN_EMAIL", "ADMIN_PASSWORD"]}
    os.environ.update(env)
    os.environ["MASTER_KEYS"] = TEST_MASTER_KEY
    os.environ.pop("ADMIN_EMAIL", None)
    os.environ.pop("ADMIN_PASSWORD", None)

    from app.auth.rate_limit import reset_rate_limit
    from app.settings import reset_settings_cache

    reset_settings_cache()
    reset_rate_limit()
    try:
        yield env
    finally:
        reset_settings_cache()
        reset_rate_limit()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _client(*, https: bool = False) -> TestClient:
    from app.main import app

    base_url = "https://testserver" if https else "http://testserver"
    return TestClient(app, base_url=base_url)


def test_bootstrap_admin_from_env(auth_env: dict[str, str], postgres_database: str) -> None:
    os.environ["ADMIN_EMAIL"] = ADMIN_EMAIL
    os.environ["ADMIN_PASSWORD"] = ADMIN_PASSWORD
    from app.settings import reset_settings_cache

    reset_settings_cache()

    with _client() as client:
        rows = _users(postgres_database)
        assert len(rows) == 1
        email, password_hash = rows[0]
        assert email == ADMIN_EMAIL
        assert password_hash.startswith("$argon2")
        assert ADMIN_PASSWORD not in password_hash

        signed_in = client.post(
            "/api/auth/sign-in",
            json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        )
        assert signed_in.status_code == 200
        cookie = _session_set_cookie(signed_in)
        assert cookie.lower().startswith("uc_session=")
        assert client.cookies.get("uc_session")


def test_first_run_setup(auth_env: dict[str, str], postgres_database: str) -> None:
    with _client() as client:
        assert _user_count(postgres_database) == 0

        first = client.post(
            "/api/auth/setup",
            json={"email": SETUP_EMAIL, "password": SETUP_PASSWORD},
        )
        assert first.status_code == 200
        assert _user_count(postgres_database) == 1
        email, password_hash = _users(postgres_database)[0]
        assert email == SETUP_EMAIL
        assert password_hash.startswith("$argon2")

        second = client.post(
            "/api/auth/setup",
            json={"email": "other@example.com", "password": "another-password"},
        )
        assert second.status_code in {409, 403}
        assert _user_count(postgres_database) == 1


def test_concurrent_setup_creates_one_admin(auth_env: dict[str, str], postgres_database: str) -> None:
    with _client() as client:
        statuses: list[int] = []

        def submit(email: str) -> None:
            response = client.post(
                "/api/auth/setup",
                json={"email": email, "password": SETUP_PASSWORD},
            )
            statuses.append(response.status_code)

        threads = [
            threading.Thread(target=submit, args=("one@example.com",)),
            threading.Thread(target=submit, args=("two@example.com",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert statuses.count(200) == 1
        assert all(status in {200, 409, 403} for status in statuses)
        assert _user_count(postgres_database) == 1


def test_cookie_flags_and_csrf(auth_env: dict[str, str], postgres_database: str) -> None:
    os.environ["ADMIN_EMAIL"] = ADMIN_EMAIL
    os.environ["ADMIN_PASSWORD"] = ADMIN_PASSWORD
    os.environ["PUBLIC_URL"] = HTTPS_PUBLIC_URL
    from app.settings import reset_settings_cache

    reset_settings_cache()

    with _client(https=True) as client:
        signed_in = client.post(
            "/api/auth/sign-in",
            json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        )
        assert signed_in.status_code == 200
        cookie = _session_set_cookie(signed_in)
        attrs = _cookie_attrs(cookie)
        assert "httponly" in attrs
        assert "secure" in attrs
        assert "samesite=lax" in attrs

        csrf_token = signed_in.json()["csrf_token"]
        assert csrf_token

        missing = client.post("/api/auth/sign-out")
        assert missing.status_code == 403

        allowed = client.post(
            "/api/auth/sign-out",
            headers={"X-CSRF-Token": csrf_token},
        )
        assert allowed.status_code == 200


def test_rate_limit(auth_env: dict[str, str]) -> None:
    os.environ["ADMIN_EMAIL"] = ADMIN_EMAIL
    os.environ["ADMIN_PASSWORD"] = ADMIN_PASSWORD
    from app.settings import reset_settings_cache

    reset_settings_cache()

    with _client() as client:
        for _ in range(5):
            failed = client.post(
                "/api/auth/sign-in",
                json={"email": ADMIN_EMAIL, "password": "wrong-password"},
            )
            assert failed.status_code == 401

        limited = client.post(
            "/api/auth/sign-in",
            json={"email": ADMIN_EMAIL, "password": "wrong-password"},
        )
        assert limited.status_code == 429
