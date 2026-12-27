from __future__ import annotations

import time

import httpx
import psycopg
import pytest

from conftest import reset_database, settings_environ

KIT_EXPORTS = ("store", "vault", "jobs", "http", "errors", "oauth")


def test_kit_exports() -> None:
    import app.kit as kit

    for name in KIT_EXPORTS:
        assert hasattr(kit, name), f"app.kit must export {name}"
        assert getattr(kit, name) is not None

    from app.kit import errors, http, jobs, oauth, store, vault

    assert store is kit.store
    assert vault is kit.vault
    assert jobs is kit.jobs
    assert http is kit.http
    assert errors is kit.errors
    assert oauth is kit.oauth


def test_jobs_enqueue_persists_a_queued_job(
    postgres_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db import configure_engine, dispose_engine, upgrade_to_head
    from app.kit import jobs
    from app.settings import reset_settings_cache

    reset_database(postgres_database)
    for name, value in settings_environ().items():
        monkeypatch.setenv(name, value)
    reset_settings_cache()
    configure_engine(postgres_database)
    try:
        upgrade_to_head()
        job = jobs.enqueue("kit.test", {"source": "kit"})
        with psycopg.connect(postgres_database) as connection:
            rows = connection.execute("SELECT id, type, payload, status FROM jobs").fetchall()
    finally:
        dispose_engine()
        reset_settings_cache()

    assert rows == [(job.id, "kit.test", {"source": "kit"}, "queued")]


def test_http_retries_429_and_5xx_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.kit import http

    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))

    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, request=request)
        if attempts["count"] == 2:
            return httpx.Response(503, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    transport = httpx.MockTransport(handler)
    response = http.request("GET", "https://provider.test/resource", transport=transport)

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert attempts["count"] == 3
    assert sleeps == [0.1, 0.2]


def test_http_stops_after_three_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.kit import http

    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        return httpx.Response(500, request=request)

    transport = httpx.MockTransport(handler)
    response = http.request("GET", "https://provider.test/fail", transport=transport)

    assert response.status_code == 500
    assert attempts["count"] == 3


def test_unfinished_kit_methods_raise_not_implemented() -> None:
    from app.kit import oauth, store, vault

    with pytest.raises(NotImplementedError):
        store.get("demo", "message", "1")
    with pytest.raises(NotImplementedError):
        vault.get("secret-name")
    with pytest.raises(NotImplementedError):
        oauth.authorization_url("demo")
