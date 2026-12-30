from __future__ import annotations

import io
import json
import logging
import socket
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from fakes.oauth_provider import FakeOAuthProvider
from fakes.webhook_receiver import FakeReceiver
from key_auth import KeyApi, bearer, running_key_api
from sqlalchemy.exc import OperationalError
from test_oauth import _complete, _create, _manage
from test_oauth import api as oauth_api  # noqa: F401  # a fixture
from test_oauth import provider as provider  # noqa: F401  # a fixture


@pytest.fixture
def receiver() -> Iterator[FakeReceiver]:
    running = FakeReceiver()
    yield running
    running.stop()


@pytest.fixture
def private_webhooks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOW_PRIVATE_WEBHOOKS", "true")


@pytest.fixture
def api(postgres_database: str, private_webhooks: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[KeyApi]:
    from app.jobs import stop_worker

    with running_key_api(postgres_database) as running:
        stop_worker()  # the tests run the jobs themselves
        yield running


@pytest.fixture
def broken(api: KeyApi, receiver: FakeReceiver) -> str:
    """Alerts are on, and an integration just stopped working."""

    turn_on(api, receiver)
    integration_id = api.create_integration("demo")
    change(integration_id, "error", "The token was revoked.", "Connect the account again.")
    return integration_id


def turn_on(api: KeyApi, receiver: FakeReceiver) -> None:
    response = api.admin.put("/api/alerts", json={"webhook_url": receiver.url}, headers=api.csrf)
    assert response.status_code == 200, response.text


def change(integration_id: str, status: str, reason: str = "Something changed.", hint: str | None = None) -> None:
    from app.integrations import set_status

    set_status(uuid.UUID(integration_id), status, reason=reason, fix_hint=hint)


def rows(api: KeyApi, statement: str) -> list[Any]:
    with psycopg.connect(api.database_url) as connection:
        return connection.execute(statement).fetchall()


def waiting(api: KeyApi) -> list[datetime]:
    return [
        row[0]
        for row in rows(
            api, "SELECT run_at FROM jobs WHERE type = 'alerts.deliver' AND status = 'queued' ORDER BY run_at"
        )
    ]


def run_due() -> None:
    from app.jobs.worker import run_once

    while run_once():
        pass


def later(api: KeyApi, minutes: float = 24 * 60) -> None:
    """Let time pass for the alerts, then run what is due."""

    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE jobs SET run_at = run_at - %s WHERE type = 'alerts.deliver' AND status = 'queued'",
            (timedelta(minutes=minutes),),
        )
    run_due()


def restart() -> None:
    from app.jobs.worker import requeue_interrupted_jobs

    requeue_interrupted_jobs()
    run_due()


def test_one_alert_and_one_recovery(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    api.admin.patch(f"/api/integrations/{broken}", json={"name": "Sales\nmailbox"}, headers=api.csrf)
    later(api, minutes=4)
    assert receiver.calls == 0
    later(api, minutes=1.1)
    assert receiver.texts == [
        "Sales mailbox (Demo) is not working.\n"
        "Status: error\n"
        "Reason: The token was revoked.\n"
        "What to do: Connect the account again.\n"
        f"http://127.0.0.1:8000/integrations/{broken}"
    ]
    later(api)
    assert receiver.calls == 1

    change(broken, "active")
    run_due()
    assert receiver.texts[1:] == [
        f"Sales mailbox (Demo) works again.\nStatus: active\nhttp://127.0.0.1:8000/integrations/{broken}"
    ]
    later(api)
    assert receiver.calls == 2
    assert rows(api, "SELECT id FROM alert_incidents") == []


def test_brief_failure_is_not_sent(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    change(broken, "active")
    later(api)
    assert receiver.calls == 0

    # The wait starts again with the next failure. The job of the first one does nothing.
    change(broken, "error")
    assert len(waiting(api)) == 1
    assert waiting(api)[0] > datetime.now(timezone.utc) + timedelta(minutes=4)
    later(api)
    assert receiver.calls == 1


def test_failure_that_changes_is_one_incident(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    change(broken, "disconnected", "The provider rejected the refresh token.", "Reconnect the account.")
    change(broken, "connecting", "Waiting for the user to connect the account.")
    later(api)
    assert receiver.calls == 1
    assert "Status: disconnected\nReason: The provider rejected the refresh token.\n" in receiver.texts[0]

    change(broken, "error", "The consent failed.")
    change(broken, "disconnected")
    later(api)
    assert receiver.calls == 1
    change(broken, "active")
    later(api)
    assert receiver.calls == 2


def test_repeated_failures_each_get_an_alert(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    later(api)
    for _ in range(2):
        change(broken, "active")
        change(broken, "error")
        later(api)
    # A recovery that was over before it could be sent is not sent.
    assert [text.split("\n")[1] for text in receiver.texts] == ["Status: error"] * 3
    change(broken, "active")
    later(api)
    assert receiver.texts[3:] == [text for text in receiver.texts if "works again" in text]
    assert receiver.calls == 4


def test_pause_before_the_alert(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    change(broken, "paused")
    change(broken, "active")
    later(api)
    assert receiver.calls == 0
    assert rows(api, "SELECT id FROM alert_incidents") == []


def test_pause_after_the_alert(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    later(api)
    change(broken, "paused")
    later(api)
    assert receiver.calls == 1
    # The channel still thinks that it is broken, so the resume tells the end of it.
    change(broken, "active")
    later(api)
    assert receiver.calls == 2
    assert "works again" in receiver.texts[1]


def test_pause_while_the_address_fails(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    receiver.status = 500
    later(api, minutes=5.1)
    change(broken, "paused")
    receiver.status = 200
    later(api)
    assert receiver.calls == 1


def test_pause_after_an_alert_that_may_have_arrived(
    api: KeyApi, receiver: FakeReceiver, broken: str
) -> None:
    receiver.silent = True
    later(api, minutes=5.1)
    receiver.silent = False
    change(broken, "paused")
    later(api)
    assert receiver.calls == 1
    change(broken, "active")
    later(api)
    assert ["works again" in text for text in receiver.texts] == [False, True]


def test_pause_while_a_recovery_waits(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    later(api)
    receiver.status = 500
    change(broken, "active")
    run_due()
    receiver.status = 200
    change(broken, "paused")
    later(api)
    assert len(receiver.texts) == 1  # it does not work now, so nobody is told that it does


def test_latest_reason_is_sent(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    change(broken, "error", "The account is closed.", "Open a new account.")
    later(api)
    assert receiver.calls == 1
    assert "Reason: The account is closed.\nWhat to do: Open a new account.\n" in receiver.texts[0]
    # The same failure again does not start another alert.
    change(broken, "error", "Still closed.")
    later(api)
    assert receiver.calls == 1


def test_failure_before_alerts_were_on(api: KeyApi, receiver: FakeReceiver) -> None:
    integration_id = api.create_integration("demo")
    change(integration_id, "error")
    turn_on(api, receiver)
    change(integration_id, "error", "Another reason.")
    later(api)
    assert receiver.calls == 0


def test_alert_that_may_have_arrived(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    """The receiver takes the alert, but no answer comes back. The recovery is told anyway."""

    receiver.silent = True
    later(api, minutes=5.1)
    assert receiver.texts[0].count("is not working") == 1
    receiver.silent = False
    change(broken, "active")
    later(api)
    assert len(receiver.texts) == 2
    assert "works again" in receiver.texts[1]


def test_alert_that_may_have_arrived_and_is_given_up(
    api: KeyApi, receiver: FakeReceiver, broken: str
) -> None:
    receiver.silent = True
    for _ in range(12):
        later(api)
    assert receiver.calls == 8
    receiver.silent = False
    change(broken, "active")
    later(api)
    assert receiver.calls == 9
    assert "works again" in receiver.texts[-1]


def test_failure_while_a_recovery_waits(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    later(api)
    receiver.status = 500
    change(broken, "active")
    run_due()
    assert receiver.calls == 2
    receiver.status = 200

    # A brief failure must not swallow the recovery that was not told yet.
    change(broken, "error")
    change(broken, "active")
    later(api)
    assert receiver.calls == 3
    assert ["works again" in text for text in receiver.texts] == [False, True]
    assert rows(api, "SELECT id FROM alert_incidents") == []


def test_deleting_the_integration_drops_the_alert(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    assert api.admin.delete(f"/api/integrations/{broken}", headers=api.csrf).status_code < 300
    run_due()
    assert rows(api, "SELECT id FROM integrations") == []
    later(api)
    assert receiver.calls == 0


def test_failing_address_is_tried_again(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    receiver.status = 500
    later(api, minutes=5.1)
    assert receiver.calls == 1
    state = api.admin.get("/api/alerts").json()
    assert state["last_error"] == "The receiver answered with status 500."
    assert state["last_error_at"] is not None
    for calls, minutes in enumerate((1, 2, 4, 8, 16, 32), start=1):
        assert len(waiting(api)) == 1
        delay = waiting(api)[0] - datetime.now(timezone.utc)
        assert timedelta(minutes=minutes - 0.5) < delay <= timedelta(minutes=minutes)
        later(api, minutes=minutes)
        assert receiver.calls == calls + 1

    receiver.status = 200
    later(api, minutes=60)
    assert len(receiver.messages) == 1
    state = api.admin.get("/api/alerts").json()
    assert state["last_error"] is None and state["last_error_at"] is None
    assert state["last_sent_at"] is not None
    assert waiting(api) == []


def test_address_that_never_answers_is_given_up(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    receiver.status = 404
    for _ in range(12):
        later(api)
    assert receiver.calls == 8
    assert waiting(api) == []

    # Nobody was told that it broke, so nobody is told that it works again.
    receiver.status = 200
    change(broken, "active")
    later(api)
    assert receiver.calls == 8
    # The next failure is a new alert.
    change(broken, "error")
    later(api)
    assert len(receiver.messages) == 1


def test_recovery_is_tried_again(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    later(api)
    receiver.status = 503
    change(broken, "active")
    run_due()
    assert receiver.calls == 2
    receiver.status = 200
    later(api)
    assert len(receiver.messages) == 2
    assert "works again" in receiver.texts[1]


def test_recovery_while_the_address_fails(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    receiver.status = 500
    later(api, minutes=5.1)
    change(broken, "active")
    receiver.status = 200
    later(api)
    assert receiver.calls == 1  # the one that was refused


def test_restart_does_not_lose_or_repeat(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    # The app stops before the alert is due.
    restart()
    assert len(waiting(api)) == 1
    later(api)
    assert receiver.calls == 1

    # The app stops after the alert was saved as sent, but before the job was.
    with psycopg.connect(api.database_url) as connection:
        connection.execute("UPDATE jobs SET status = 'running' WHERE type = 'alerts.deliver'")
    restart()
    assert receiver.calls == 1

    change(broken, "active")
    run_due()
    with psycopg.connect(api.database_url) as connection:
        connection.execute("UPDATE jobs SET status = 'running' WHERE type = 'alerts.deliver'")
    restart()
    assert receiver.calls == 2


def test_restart_after_a_failed_try(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    receiver.status = 500
    later(api, minutes=5.1)
    assert receiver.calls == 1
    # The app stops after the next try was queued, but before this job was saved as failed.
    with psycopg.connect(api.database_url) as connection:
        connection.execute("UPDATE jobs SET status = 'running' WHERE type = 'alerts.deliver' AND status = 'failed'")
    restart()
    assert receiver.calls == 1
    assert len(waiting(api)) == 1


def test_stop_during_a_database_outage(
    api: KeyApi, receiver: FakeReceiver, broken: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.alerts import incidents
    from app.jobs import worker

    real = incidents._sent

    def down(*_args: Any) -> None:
        raise OperationalError("SELECT 1", {}, Exception("down"))

    worker._stop.set()
    monkeypatch.setattr(incidents, "_sent", down)
    with pytest.raises(worker.WorkerStopping):
        later(api)
    monkeypatch.setattr(incidents, "_sent", real)
    # Whether the alert arrived was not saved, so it is sent again rather than lost.
    assert rows(api, "SELECT status FROM jobs WHERE type = 'alerts.deliver'") == [("running",)]
    restart()
    change(broken, "active")
    later(api)
    assert ["works again" in text for text in receiver.texts] == [False, False, True]


def test_new_alert_replaces_a_recovery_that_waits(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    later(api)
    receiver.status = 500
    change(broken, "active")
    run_due()
    receiver.status = 200
    change(broken, "error")
    # Only the new alert is due. The recovery that waited is over, also when it is due after the next one.
    later(api)
    change(broken, "active")
    later(api)
    later(api)
    assert ["works again" in text for text in receiver.texts] == [False, False, True]


def cut_off(api: KeyApi) -> None:
    """Stop the app after the alert was marked as being sent, and before the call."""

    from app.alerts.incidents import _begin

    incident_id = rows(api, "SELECT id FROM alert_incidents")[0][0]
    assert _begin(incident_id, "alert", 1) is not None
    with psycopg.connect(api.database_url) as connection:
        connection.execute("UPDATE jobs SET status = 'running' WHERE type = 'alerts.deliver'")


def test_restart_while_sending(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    cut_off(api)
    later(api)
    with psycopg.connect(api.database_url) as connection:
        connection.execute("UPDATE jobs SET run_at = now() WHERE type = 'alerts.deliver'")
    restart()
    assert receiver.calls == 1
    assert "is not working" in receiver.texts[0]


def test_recovery_after_a_restart_while_sending(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    cut_off(api)
    change(broken, "active")
    with psycopg.connect(api.database_url) as connection:
        connection.execute("UPDATE jobs SET run_at = now() WHERE type = 'alerts.deliver'")
    restart()
    # The alert may have arrived, so only the end of it is told.
    assert len(receiver.texts) == 1
    assert "works again" in receiver.texts[0]


@pytest.mark.parametrize("accepted", [True, False])
def test_recovery_during_the_call(
    api: KeyApi, receiver: FakeReceiver, broken: str, monkeypatch: pytest.MonkeyPatch, accepted: bool
) -> None:
    from app.alerts import incidents
    from app.outbound import post_json

    send = post_json

    def recover_meanwhile(url: str, body: dict[str, Any]) -> None:
        monkeypatch.setattr(incidents, "post_json", send)
        change(broken, "active")
        send(url, body)

    monkeypatch.setattr(incidents, "post_json", recover_meanwhile)
    receiver.status = 200 if accepted else 500
    later(api)
    receiver.status = 200
    later(api)
    assert len(receiver.texts) == (2 if accepted else 0)
    assert rows(api, "SELECT id FROM alert_incidents") == []


@pytest.mark.parametrize("step", ["_begin", "_sent"])
def test_database_outage_does_not_lose_or_repeat(
    api: KeyApi, receiver: FakeReceiver, broken: str, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    from app.alerts import incidents
    from app.jobs import worker

    real = getattr(incidents, step)

    def down(*args: Any) -> Any:
        monkeypatch.setattr(incidents, step, real)
        raise OperationalError("SELECT 1", {}, Exception("down"))

    worker._stop.clear()
    monkeypatch.setattr(worker, "SAVE_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(incidents, step, down)
    later(api)
    later(api)
    assert receiver.calls == 1
    state = api.admin.get("/api/alerts").json()
    assert state["last_error"] is None and state["last_sent_at"] is not None
    # It was saved as sent, so the recovery is told too.
    change(broken, "active")
    later(api)
    assert receiver.calls == 2


def test_unexpected_error_is_logged_and_tried_again(
    api: KeyApi,
    receiver: FakeReceiver,
    broken: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.alerts import incidents

    def fail(*_args: Any) -> None:
        raise RuntimeError("internal text")

    with monkeypatch.context() as patch:
        patch.setattr(incidents, "post_json", fail)
        later(api)
    assert "Could not send an alert: RuntimeError" in caplog.text
    assert api.admin.get("/api/alerts").json()["last_error"].startswith("The message could not be sent.")
    later(api)
    assert receiver.calls == 1


def test_changes_at_the_same_time_make_one_incident(api: KeyApi, receiver: FakeReceiver) -> None:
    turn_on(api, receiver)
    integration_id = api.create_integration("demo")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: change(integration_id, "error"), range(8)))
    assert len(rows(api, "SELECT id FROM alert_incidents")) == 1
    assert len(rows(api, "SELECT id FROM integration_status_history WHERE new_status = 'error'")) == 1
    later(api)
    assert receiver.calls == 1


def test_alert_is_saved_with_the_status(
    api: KeyApi, receiver: FakeReceiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.alerts import incidents

    turn_on(api, receiver)
    integration_id = api.create_integration("demo")

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("cut off")

    monkeypatch.setattr(incidents, "add_job", fail)
    with pytest.raises(RuntimeError):
        change(integration_id, "error")
    assert api.admin.get(f"/api/integrations/{integration_id}").json()["status"] == "active"
    assert rows(api, "SELECT id FROM alert_incidents") == []


def test_no_secret_is_sent_or_stored(api: KeyApi, receiver: FakeReceiver) -> None:
    from app.logging import clear_context, remember_secret

    headers = {**api.csrf, "Idempotency-Key": "alerts-1"}
    saved = api.admin.put("/api/alerts", json={"webhook_url": receiver.url}, headers=headers)
    assert saved.status_code == 200, saved.text
    integration_id = api.create_integration("demo")
    remember_secret("provider-secret-value")
    change(integration_id, "error", "The provider refused provider-secret-value.", "Replace provider-secret-value.")
    clear_context()
    later(api)
    assert "Reason: The provider refused [redacted].\nWhat to do: Replace [redacted].\n" in receiver.texts[0]

    receiver.status = 500
    test = api.admin.post("/api/alerts/test", headers=api.csrf)
    assert test.json()["ok"] is False
    assert "made-up-token" not in test.text + api.admin.get("/api/alerts").text
    manager = bearer(api.create_key("all", ("manage",)))
    assert api.anonymous.post("/api/alerts/test", headers=manager).status_code == 200
    for table in ("alert_settings", "alert_incidents", "install_secrets", "jobs", "idempotency_keys", "api_call_log"):
        stored = rows(api, f"SELECT * FROM {table}")
        assert stored, table
        assert "made-up-token" not in str(stored)


def test_the_address_is_not_logged(
    api: KeyApi, receiver: FakeReceiver, broken: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.logging import JsonFormatter, RedactionFilter

    # With a host name, httpx logs another address than the saved one: the host is an IP address there.
    real = socket.getaddrinfo
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, *args, **kw: real("127.0.0.1" if host == "chat.lan" else host, *args, **kw)
    )
    url = receiver.url.replace("127.0.0.1", "chat.lan")
    saved = api.admin.put("/api/alerts", json={"webhook_url": url}, headers=api.csrf)
    assert saved.json()["webhook_host"] == "chat.lan"

    lines = io.StringIO()
    handler = logging.StreamHandler(lines)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())
    logging.getLogger().addHandler(handler)
    try:
        later(api)
        api.admin.post("/api/alerts/test", headers=api.csrf)
    finally:
        logging.getLogger().removeHandler(handler)
    assert receiver.calls == 2
    assert lines.getvalue().count(f"HTTP Request: POST http://127.0.0.1:{receiver.port}[redacted]") == 2
    assert "made-up-token" not in lines.getvalue()
    calls = [json.loads(line) for line in lines.getvalue().splitlines() if "[redacted]" in line]
    assert calls[0]["job_id"] and calls[1]["request_id"]


def test_turning_alerts_off_drops_what_waits(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    for _ in range(2):
        response = api.admin.delete("/api/alerts", headers=api.csrf)
        assert response.status_code == 200, response.text
        assert response.json()["enabled"] is False
    later(api)
    # What was broken before alerts were on again is not reported, and neither is its recovery.
    turn_on(api, receiver)
    change(broken, "active")
    later(api)
    assert receiver.calls == 0
    assert len(rows(api, "SELECT name FROM install_secrets")) == 1


def test_settings_and_test_alert(api: KeyApi, receiver: FakeReceiver) -> None:
    off = {"enabled": False, "webhook_host": None, "last_sent_at": None, "last_error": None, "last_error_at": None}
    assert api.admin.get("/api/alerts").json() == off
    refused = api.admin.post("/api/alerts/test", headers=api.csrf)
    assert refused.status_code == 409

    turn_on(api, receiver)
    assert api.admin.get("/api/alerts").json() == {**off, "enabled": True, "webhook_host": "127.0.0.1"}
    sent = api.admin.post("/api/alerts/test", headers=api.csrf)
    assert sent.json() == {"ok": True, "message": "The receiver accepted the test alert.", "hint": None}
    assert "test alert" in receiver.texts[0]
    assert api.admin.get("/api/alerts").json()["last_sent_at"] is not None

    receiver.status = 410
    failed = api.admin.post("/api/alerts/test", headers=api.csrf)
    assert failed.status_code == 200
    assert failed.json()["ok"] is False
    assert "410" in failed.json()["message"]
    assert receiver.calls == 2  # a test is not tried again
    # A new address starts without the error of the old one.
    turn_on(api, receiver)
    assert api.admin.get("/api/alerts").json()["last_error"] is None


def test_private_address_is_refused(api: KeyApi, receiver: FakeReceiver, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.settings import reset_settings_cache

    monkeypatch.setenv("ALLOW_PRIVATE_WEBHOOKS", "false")
    reset_settings_cache()
    for url in ("https://127.0.0.1/made-up-token", "https://169.254.169.254/made-up-token", receiver.url, "x"):
        response = api.admin.put("/api/alerts", json={"webhook_url": url}, headers=api.csrf)
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "invalid_request"
        assert "made-up-token" not in response.text
    long = api.admin.put(
        "/api/alerts", json={"webhook_url": "https://made-up-token/" + "x" * 3000}, headers=api.csrf
    )
    assert long.status_code == 422
    assert "made-up-token" not in long.text
    assert api.admin.get("/api/alerts").json()["enabled"] is False


def test_who_may_change_alerts(api: KeyApi, receiver: FakeReceiver) -> None:
    body = {"webhook_url": receiver.url}
    assert api.anonymous.get("/api/alerts").status_code == 401
    one = bearer(api.create_key("demo", ("read", "write", "manage")))
    reader = bearer(api.create_key("all", ("read",)))
    for headers in (one, reader):
        assert api.anonymous.put("/api/alerts", json=body, headers=headers).status_code == 403
        assert api.anonymous.delete("/api/alerts", headers=headers).status_code == 403
        assert api.anonymous.post("/api/alerts/test", headers=headers).status_code == 403
    assert api.anonymous.get("/api/alerts", headers=one).status_code == 403
    assert api.anonymous.get("/api/alerts", headers=reader).status_code == 200
    manager = bearer(api.create_key("all", ("read", "manage")))
    assert api.anonymous.put("/api/alerts", json=body, headers=manager).status_code == 200


def test_address_survives_a_key_rotation(
    api: KeyApi, receiver: FakeReceiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64

    from app.settings import reset_settings_cache
    from app.vault import rotate_keys
    from conftest import TEST_MASTER_KEY

    turn_on(api, receiver)
    new = base64.standard_b64encode(b"n" * 32).decode("ascii")
    monkeypatch.setenv("MASTER_KEYS", f"{new},{TEST_MASTER_KEY}")
    reset_settings_cache()
    assert rotate_keys() == 1
    assert rotate_keys() == 0
    monkeypatch.setenv("MASTER_KEYS", new)
    reset_settings_cache()
    assert api.admin.post("/api/alerts/test", headers=api.csrf).json()["ok"] is True

    # Without the key, the page still opens and says what to do.
    monkeypatch.setenv("MASTER_KEYS", TEST_MASTER_KEY)
    reset_settings_cache()
    state = api.admin.get("/api/alerts").json()
    assert (state["enabled"], state["webhook_host"]) == (True, None)
    test = api.admin.post("/api/alerts/test", headers=api.csrf).json()
    assert test["ok"] is False
    assert "MASTER_KEYS" in test["hint"]


def test_body_for_chat_tools(postgres_database: str) -> None:
    from app.alerts.messages import message_body

    text = "<!channel> & co"
    assert message_body("https://chat.example.com/x", text) == {"text": text}
    assert message_body("https://hooks.slack.com/services/x", text) == {"text": "&lt;!channel&gt; &amp; co"}
    for host in ("discord.com", "ptb.discord.com", "discordapp.com"):
        assert message_body(f"https://{host}/api/webhooks/x", text) == {
            "content": text,
            "allowed_mentions": {"parse": []},
        }
    assert "text" in message_body("https://notdiscord.com/x", text)
    assert "text" in message_body("https://discord.com/api/webhooks/x/slack", text)


def test_a_name_does_not_notify_a_channel(api: KeyApi, receiver: FakeReceiver, broken: str) -> None:
    change(broken, "error", "@channel <!here> <users/all> ask help@example.com")
    api.admin.patch(f"/api/integrations/{broken}", json={"name": "@all"}, headers=api.csrf)
    later(api)
    assert receiver.texts[0].startswith("@\u200ball (Demo)")
    assert "@\u200bchannel <\u200b!here> <\u200busers/all> ask help@example.com" in receiver.texts[0]


def test_long_text_fits_in_a_chat_message(api: KeyApi, receiver: FakeReceiver) -> None:
    turn_on(api, receiver)
    integration_id = api.create_integration("demo")
    change(integration_id, "error", "r" * 5000, "h" * 5000)
    later(api)
    assert len(receiver.texts[0]) < 2000
    assert receiver.texts[0].endswith(f"/integrations/{integration_id}")


def test_revoked_token_and_reconnect(
    private_webhooks: None,
    oauth_api: KeyApi,  # noqa: F811
    provider: FakeOAuthProvider,  # noqa: F811
    receiver: FakeReceiver,
) -> None:
    """The provider revokes the token: one alert. The person connects again: one recovery message."""

    from app.jobs import stop_worker
    from app.vault import encrypt_secret

    stop_worker()
    turn_on(oauth_api, receiver)
    headers = _manage(oauth_api)
    integration_id = _create(oauth_api, headers)["id"]
    assert _complete(oauth_api, headers, integration_id).status_code == 200

    provider.reject_refresh = True
    expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    encrypt_secret(uuid.UUID(integration_id), "oauth_expires_at", expired)
    for _ in range(3):
        refused = oauth_api.anonymous.get(f"/oauthdemo-integration/{integration_id}/ping", headers=headers)
        assert refused.status_code == 409
    later(oauth_api)
    later(oauth_api)
    assert len(receiver.texts) == 1
    assert "Status: disconnected\nReason: The provider rejected the refresh token." in receiver.texts[0]

    provider.reject_refresh = False
    assert _complete(oauth_api, headers, integration_id).status_code == 200
    later(oauth_api)
    later(oauth_api)
    assert len(receiver.texts) == 2
    assert "works again" in receiver.texts[1]
    sent = json.dumps(receiver.messages)
    assert provider.access_token not in sent and provider.refresh_token not in sent
