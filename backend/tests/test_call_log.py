from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from key_auth import DEMO_SETTINGS, KeyApi, bearer, running_key_api
from psycopg.rows import dict_row

BODY_MARKER = "body-marker-uc40"


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def rows(api: KeyApi, where: str = "TRUE", *params: Any) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url, row_factory=dict_row) as connection:
        return connection.execute(
            f"SELECT * FROM api_call_log WHERE {where} ORDER BY time",
            params,
        ).fetchall()


def insert_row(api: KeyApi, **values: Any) -> str:
    row = {
        "id": uuid.uuid4(),
        "time": datetime.now(timezone.utc),
        "key_id": None,
        "integration_id": None,
        "method": "GET",
        "path": "/api/seeded",
        "status": 200,
        "duration_ms": 1,
        "request_id": "seeded",
        **values,
    }
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            """
            INSERT INTO api_call_log
            VALUES (%(id)s, %(time)s, %(key_id)s, %(integration_id)s, %(method)s, %(path)s,
                    %(status)s, %(duration_ms)s, %(request_id)s)
            """,
            row,
        )
    return str(row["id"])


def test_records_call(api: KeyApi) -> None:
    key = api.create_key("all", ("read", "manage"))
    demo_id = api.create_integration("demo")
    before = datetime.now(timezone.utc)

    ping = f"/demo-integration/{demo_id}/ping"
    for number, headers in enumerate((bearer(key), {"X-API-Key": key["key"]})):
        response = api.anonymous.get(
            ping,
            params={"token": BODY_MARKER},
            headers={**headers, "X-Request-Id": f"req-{number}"},
        )
        assert response.status_code == 200, response.text
        [row] = rows(api, "request_id = %s", f"req-{number}")
        assert before <= row["time"] <= datetime.now(timezone.utc)
        assert str(row["key_id"]) == key["id"]
        assert str(row["integration_id"]) == demo_id
        assert row["method"] == "GET"
        assert row["path"] == ping
        assert row["status"] == 200
        assert 0 <= row["duration_ms"] < 60_000

    # A call with a body. The new integration's id is recorded although the path has none.
    created = api.anonymous.post(
        "/api/integrations",
        json={"connector_slug": "demo", "settings": {**DEMO_SETTINGS, "notes": BODY_MARKER}},
        headers={**bearer(key), "X-Request-Id": "req-body"},
    )
    assert created.status_code == 200, created.text
    [row] = rows(api, "request_id = 'req-body'")
    assert str(row["integration_id"]) == created.json()["id"]
    assert (row["method"], row["path"], row["status"]) == ("POST", "/api/integrations", 200)

    # Creating a key returns its secret in the response body.
    stored = json.dumps(rows(api), default=str)
    listed = api.anonymous.get("/api/call-log", headers=bearer(key)).text
    for text in (stored, listed):
        assert "req-body" in text
        assert BODY_MARKER not in text
        assert DEMO_SETTINGS["api_token"] not in text
        assert key["key"] not in text
        assert key["key"].removeprefix(f"ck_{key['prefix']}_") not in text


def test_records_refused_and_failed_calls(api: KeyApi, monkeypatch: pytest.MonkeyPatch) -> None:
    client = api.anonymous
    assert client.get("/api/connectors", headers={"X-Request-Id": "no-key"}).status_code == 401
    [row] = rows(api, "request_id = 'no-key'")
    assert (row["key_id"], row["status"]) == (None, 401)

    revoked = api.create_key()
    api.set_column(revoked["id"], "revoked_at", datetime.now(timezone.utc))
    refused = client.get("/api/connectors", headers={**bearer(revoked), "X-Request-Id": "revoked"})
    assert refused.status_code == 401
    assert revoked["id"] not in refused.text
    [row] = rows(api, "request_id = 'revoked'")
    assert (str(row["key_id"]), row["status"]) == (revoked["id"], 401)

    def broken() -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr("app.main.enabled_connectors", broken)
    crashing = TestClient(api.admin.app, raise_server_exceptions=False)
    headers = {**bearer(api.create_key()), "X-Request-Id": "crash"}
    assert crashing.get("/api/connectors", headers=headers).status_code == 500
    [row] = rows(api, "request_id = 'crash'")
    assert row["status"] == 500


def test_only_api_calls_are_logged(api: KeyApi) -> None:
    before = len(rows(api))
    for path in ("/api/health", "/openapi.json", "/activity"):
        api.anonymous.get(path)
    assert len(rows(api)) == before
    # A web session call is logged without a key.
    assert api.admin.get("/api/connectors").status_code == 200
    assert [row["key_id"] for row in rows(api, "path = '/api/connectors'")] == [None]


def test_request_id_and_path_hold_no_credentials(api: KeyApi) -> None:
    key = api.create_key()
    headers = bearer(key)
    for sent in ("", "has space", "x" * 129, key["key"]):
        api.anonymous.get("/api/connectors", headers={**headers, "X-Request-Id": sent})
    api.anonymous.get("/api/connectors", headers=headers)
    generated = [row["request_id"] for row in rows(api, "path = '/api/connectors'")]
    assert len({uuid.UUID(value) for value in generated}) == 5

    api.anonymous.get(f"/api/keys/{key['key']}%00", headers=headers)
    [row] = rows(api, "path LIKE '/api/keys/%%'")
    assert row["path"] == "/api/keys/ck_[redacted]"

    # A key is also found inside other text, and a cut-off key is still redacted.
    for sent, logged in (
        (f"/api/x/2F{key['key']}", "/api/x/2Fck_[redacted]"),
        (f"/api/x/{key['key'][:-4]}", "/api/x/ck_[redacted]"),
    ):
        api.anonymous.get(sent, headers={**headers, "X-Request-Id": "in-path"})
        assert rows(api, "request_id = 'in-path'")[-1]["path"] == logged


def test_text_that_only_looks_like_a_key_is_kept(api: KeyApi) -> None:
    headers = {**bearer(api.create_key()), "X-Request-Id": "callback_42"}
    api.anonymous.get("/api/stock_items/track_7", headers=headers)
    [row] = rows(api, "request_id = 'callback_42'")
    assert row["path"] == "/api/stock_items/track_7"


def test_call_succeeds_when_the_log_cannot_be_written(api: KeyApi) -> None:
    headers = bearer(api.create_key())
    with psycopg.connect(api.database_url) as connection:
        connection.execute("ALTER TABLE api_call_log RENAME TO api_call_log_gone")
    assert api.anonymous.get("/api/connectors", headers=headers).status_code == 200


def test_filters(api: KeyApi) -> None:
    keys = [uuid.uuid4(), uuid.uuid4()]
    integrations = [uuid.uuid4(), uuid.uuid4()]
    statuses = [200, 404]
    start = datetime.now(timezone.utc)
    seeded = {}
    for number, (key, integration, status) in enumerate(
        (k, i, s) for k in keys for i in integrations for s in statuses
    ):
        call_id = insert_row(
            api,
            time=start + timedelta(seconds=number),
            key_id=key,
            integration_id=integration,
            status=status,
        )
        seeded[call_id] = (str(key), str(integration), status)

    def fetch(**params: Any) -> list[dict[str, Any]]:
        response = api.admin.get("/api/call-log", params=params)
        assert response.status_code == 200, response.text
        calls: list[dict[str, Any]] = response.json()["calls"]
        return calls

    names = ("key_id", "integration_id", "status")
    for position, name in enumerate(names):
        wanted = (str(keys[0]), str(integrations[0]), 404)[position]
        found = fetch(**{name: wanted})
        assert found and all(call[name] == wanted for call in found)
        expected = {call_id for call_id, values in seeded.items() if values[position] == wanted}
        assert {call["id"] for call in found if call["request_id"] == "seeded"} == expected

    [only] = fetch(key_id=keys[1], integration_id=integrations[0], status=404)
    assert seeded[only["id"]] == (str(keys[1]), str(integrations[0]), 404)

    # Newest first, cut at the limit.
    assert [call["id"] for call in fetch(limit=3)] == list(reversed(seeded))[:3]

    for bad in ({"key_id": "x"}, {"integration_id": "x"}, {"status": "ok"}, {"limit": 0}, {"limit": 501}):
        assert api.admin.get("/api/call-log", params=bad).status_code == 422


def test_log_needs_read_on_all_integrations(api: KeyApi) -> None:
    client = api.anonymous
    assert client.get("/api/call-log").status_code == 401
    for reach, permission, scope in (("all", "manage", "read"), ("demo", "read", "integrations:all")):
        response = client.get("/api/call-log", headers=bearer(api.create_key(reach, (permission,))))
        assert response.status_code == 403
        assert response.json()["error"]["details"]["missing_scope"] == scope


def retention_jobs(api: KeyApi, status: str) -> list[dict[str, Any]]:
    with psycopg.connect(api.database_url, row_factory=dict_row) as connection:
        return connection.execute(
            "SELECT * FROM jobs WHERE type = 'call_log.retention' AND status = %s", (status,)
        ).fetchall()


def wait_for_finished_runs(api: KeyApi, count: int) -> None:
    deadline = time.time() + 5
    while time.time() < deadline:
        if len(retention_jobs(api, "succeeded")) >= count:
            return
        time.sleep(0.05)
    raise AssertionError(f"{count} retention jobs did not finish")


def test_retention_30_days(api: KeyApi) -> None:
    from app.call_log.retention import RETENTION_JOB, start_retention
    from app.jobs import enqueue

    # Starting the app runs the job once and queues the next day's run.
    wait_for_finished_runs(api, 1)
    now = datetime.now(timezone.utc)
    old = insert_row(api, time=now - timedelta(days=31))
    kept = insert_row(api, time=now - timedelta(days=29))

    enqueue(RETENTION_JOB)
    wait_for_finished_runs(api, 2)
    remaining = {str(row["id"]) for row in rows(api)}
    assert old not in remaining
    assert kept in remaining

    # Still one next run, about a day away, also after a restart.
    start_retention()
    [following] = retention_jobs(api, "queued")
    assert timedelta(hours=23) < following["run_at"] - now <= timedelta(days=1)


def test_retention_setting(api: KeyApi, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.call_log.retention import run_retention_job
    from app.settings import SettingsError, load_settings

    row = insert_row(api, time=datetime.now(timezone.utc) - timedelta(days=8))
    monkeypatch.setenv("CALL_LOG_RETENTION_DAYS", "7")
    assert run_retention_job({}) == {"deleted": 1}
    assert row not in {str(item["id"]) for item in rows(api)}

    for bad in ("0", "3651", "month"):
        monkeypatch.setenv("CALL_LOG_RETENTION_DAYS", bad)
        with pytest.raises(SettingsError, match="CALL_LOG_RETENTION_DAYS"):
            load_settings()
