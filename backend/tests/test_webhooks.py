from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from fakes.webhook_receiver import FakeReceiver
from key_auth import KeyApi, bearer, running_key_api
from sqlalchemy.exc import OperationalError

ALL_EVENTS = ["record.added", "record.updated", "record.deleted"]


@pytest.fixture
def receiver() -> Iterator[FakeReceiver]:
    running = FakeReceiver()
    yield running
    running.stop()


@pytest.fixture
def api(postgres_database: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[KeyApi]:
    from fakes.connectors import demo

    from app.jobs import stop_worker

    monkeypatch.setenv("ALLOW_PRIVATE_WEBHOOKS", "true")
    demo.reset_sync_fakes()
    with running_key_api(postgres_database) as running:
        stop_worker()  # the tests run the jobs themselves
        yield running
    demo.reset_sync_fakes()


@pytest.fixture
def integration_id(api: KeyApi) -> str:
    return api.create_integration("demo")


@pytest.fixture
def webhook(api: KeyApi, receiver: FakeReceiver, integration_id: str) -> dict[str, Any]:
    return create(api, integration_id, receiver.url)


def verify(secret: str, headers: dict[str, str], body: bytes) -> None:
    """Check a delivery with the very code that the API docs give to a receiver."""

    from app.webhooks.signing import VERIFY_TEXT

    example = re.search(r"```python\n(.*?)```", VERIFY_TEXT, re.DOTALL)
    assert example is not None
    names: dict[str, Any] = {}
    exec(example.group(1), names)  # noqa: S102
    assert names["is_genuine"](secret, headers, body)
    assert not names["is_genuine"](secret, headers, body + b" ")
    assert not names["is_genuine"]("whsec_b3RoZXI=", headers, body)
    late = {**headers, "webhook-timestamp": str(int(headers["webhook-timestamp"]) - 301)}
    assert not names["is_genuine"](secret, late, body)


def create(api: KeyApi, integration_id: str, url: str, events: list[str] | None = None) -> dict[str, Any]:
    response = api.admin.post(
        path(integration_id),
        json={"url": url, "resource_types": ["message"], "events": events or ALL_EVENTS},
        headers=api.csrf,
    )
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def path(integration_id: str, webhook: dict[str, Any] | None = None, rest: str = "") -> str:
    base = f"/api/integrations/{integration_id}/webhooks"
    return base if webhook is None else f"{base}/{webhook['id']}{rest}"


def store(integration_id: str, *external_ids: str, subject: str = "Hello") -> None:
    from app.kit import store as kit_store

    kit_store.upsert_many(
        integration_id,
        "message",
        [{"external_id": item, "data": {"id": item, "subject": subject}} for item in external_ids],
    )


def run_due() -> None:
    from app.jobs.worker import run_once

    while run_once():
        pass


def later(api: KeyApi, minutes: float = 24 * 60) -> None:
    """Let time pass for the webhooks, then run what is due."""

    wait = (timedelta(minutes=minutes),)
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE jobs SET run_at = run_at - %s WHERE type = 'webhooks.deliver' AND status = 'queued'", wait
        )
        connection.execute("UPDATE webhooks SET retry_at = retry_at - %s", wait)
    run_due()


def rows(api: KeyApi, statement: str) -> list[Any]:
    with psycopg.connect(api.database_url) as connection:
        return connection.execute(statement).fetchall()


def state(api: KeyApi, webhook: dict[str, Any]) -> dict[str, Any]:
    listed: list[dict[str, Any]] = api.admin.get(path(webhook["integration_id"])).json()["items"]
    return next(item for item in listed if item["id"] == webhook["id"])


def deliveries(api: KeyApi, webhook: dict[str, Any]) -> list[dict[str, Any]]:
    response = api.admin.get(path(webhook["integration_id"], webhook, "/deliveries"))
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def sync(api: KeyApi, integration_id: str, mode: str) -> None:
    started = api.admin.post(
        f"/api/integrations/{integration_id}/sync", json={"resource": "message", "mode": mode}, headers=api.csrf
    )
    assert started.status_code == 202, started.text
    run_due()


def test_each_change_is_sent_once_and_signed(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any]
) -> None:
    from app.kit import store as kit_store

    store(integration_id, "m-1", subject="Private words")
    store(integration_id, "m-1", subject="Private words")  # nothing changed
    store(integration_id, "m-1", subject="Other words")
    kit_store.soft_delete(integration_id, "message", "m-1")
    kit_store.soft_delete(integration_id, "message", "m-1")
    store(integration_id, "m-1", subject="Other words")
    run_due()

    assert [message["type"] for message in receiver.messages] == [*ALL_EVENTS, "record.added"]
    first = receiver.messages[0]
    assert set(first) == {"id", "type", "integration_id", "resource_type", "external_id", "time"}
    assert (first["integration_id"], first["resource_type"], first["external_id"]) == (integration_id, "message", "m-1")
    assert datetime.fromisoformat(first["time"]).tzinfo is not None
    assert len({message["id"] for message in receiver.messages}) == 4
    for headers, body in receiver.requests:
        assert b"words" not in body
        assert headers["content-type"] == "application/json"
        assert headers["webhook-id"].encode() in body
        verify(webhook["secret"], headers, body)

    listed = deliveries(api, webhook)
    assert {item["status"] for item in listed} == {"delivered"}
    assert {item["id"] for item in listed} == {message["id"] for message in receiver.messages}
    run_due()
    assert receiver.calls == 4


def test_signature_of_the_specification() -> None:
    """The example of the Standard Webhooks specification."""

    from app.webhooks.signing import signed_headers

    headers = signed_headers(
        "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw",
        "msg_p5jXN8AQM9LWM0D4loKWxJek",
        1614265330,
        b'{"test": 2432232314}',
    )
    assert headers["webhook-signature"] == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_only_what_was_asked_for(api: KeyApi, receiver: FakeReceiver, integration_id: str) -> None:
    from app.kit import store as kit_store

    create(api, integration_id, receiver.url, ["record.deleted"])
    other = api.create_integration("demo")
    store(other, "m-9")
    kit_store.soft_delete(other, "message", "m-9")
    store(integration_id, "m-1", "m-2")
    kit_store.soft_delete_many(integration_id, "message", ["m-1", "m-1", "m-404"])
    run_due()
    assert [(item["type"], item["external_id"]) for item in receiver.messages] == [("record.deleted", "m-1")]


def test_first_load_and_full_resync_send_nothing(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any]
) -> None:
    from fakes.connectors import demo

    sync(api, integration_id, "incremental")  # nothing was synced before, so every record is new
    demo.provider_messages.pop()
    demo.provider_messages[0]["subject"] = "Changed"
    demo.provider_messages.append({"id": "m-3", "subject": "Third"})
    sync(api, integration_id, "full")
    assert len(rows(api, "SELECT id FROM records")) == 3
    assert rows(api, "SELECT id FROM webhook_deliveries") == []

    demo.provider_messages.append({"id": "m-4", "subject": "Fourth"})
    sync(api, integration_id, "incremental")
    assert [message["external_id"] for message in receiver.messages] == ["m-4"]


def test_failing_receiver_is_tried_again(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any]
) -> None:
    receiver.status = 500
    store(integration_id, "m-1", "m-2")
    run_due()
    assert receiver.calls == 1  # the second event waits behind the first
    assert state(api, webhook)["waiting"] == 2
    newest = {item["external_id"]: item for item in deliveries(api, webhook)}
    assert (newest["m-1"]["status"], newest["m-1"]["attempts"]) == ("failed", 1)
    assert newest["m-1"]["last_error"] == "The receiver answered with status 500."
    assert (newest["m-2"]["status"], newest["m-2"]["attempts"]) == ("queued", 0)

    store(integration_id, "m-3")  # a new event does not shorten the wait
    run_due()
    assert receiver.calls == 1

    for tried, minutes in enumerate((1, 2, 4), start=1):
        retry_at = datetime.fromisoformat(state(api, webhook)["retry_at"])
        wait = retry_at - datetime.now(timezone.utc)
        assert timedelta(minutes=minutes - 0.5) < wait <= timedelta(minutes=minutes)
        later(api, minutes=minutes)
        assert receiver.calls == tried + 1

    receiver.status = 200
    later(api, minutes=8)
    assert [message["external_id"] for message in receiver.messages] == ["m-1", "m-2", "m-3"]
    # Every try had the same event id, and a signature of its own time.
    assert len({headers["webhook-id"] for headers, _ in receiver.requests[:5]}) == 1
    for headers, body in receiver.requests:
        verify(webhook["secret"], headers, body)
    after = state(api, webhook)
    assert (after["waiting"], after["retry_at"], after["enabled"]) == (0, None, True)


def test_webhook_is_turned_off_and_on_again(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any]
) -> None:
    receiver.status = 404
    store(integration_id, "m-1")
    run_due()
    for _ in range(12):
        later(api)
    assert receiver.calls == 8
    off = state(api, webhook)
    assert off["enabled"] is False
    assert off["disabled_reason"] == "8 tries in a row failed. The last one: The receiver answered with status 404."

    store(integration_id, "m-2")  # not kept: the webhook is off
    receiver.status = 200
    later(api)
    assert receiver.calls == 8

    changed = api.admin.patch(path(integration_id, webhook), json={"enabled": True}, headers=api.csrf)
    assert changed.status_code == 200, changed.text
    assert (changed.json()["enabled"], changed.json()["disabled_reason"]) == (True, None)
    store(integration_id, "m-3")
    run_due()
    assert [message["external_id"] for message in receiver.messages] == ["m-1", "m-3"]


def test_turned_off_by_a_person(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any]
) -> None:
    store(integration_id, "m-1")
    api.admin.patch(path(integration_id, webhook), json={"enabled": False}, headers=api.csrf)
    run_due()
    assert receiver.calls == 0
    assert state(api, webhook)["disabled_reason"] is None


def test_restart_does_not_lose_an_event(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.jobs import worker
    from app.jobs.worker import requeue_interrupted_jobs
    from app.webhooks import deliver

    store(integration_id, "m-1")
    requeue_interrupted_jobs()

    # The receiver takes the event, and the app stops before that is saved.
    def down(*_args: Any) -> None:
        raise OperationalError("SELECT 1", {}, Exception("down"))

    worker._stop.set()
    with monkeypatch.context() as patch:
        patch.setattr(deliver, "_delivered", down)
        with pytest.raises(worker.WorkerStopping):
            run_due()
    assert receiver.calls == 1
    assert deliveries(api, webhook)[0]["status"] == "queued"

    requeue_interrupted_jobs()
    run_due()
    assert receiver.calls == 2
    assert receiver.messages[0] == receiver.messages[1]  # the same id, so the receiver can drop one
    assert deliveries(api, webhook)[0]["status"] == "delivered"


def test_event_is_saved_with_the_record(api: KeyApi, integration_id: str, webhook: dict[str, Any]) -> None:
    from app.db import get_session_factory
    from app.kit import store as kit_store

    data = {"id": "m-1", "subject": "x"}
    with pytest.raises(RuntimeError), get_session_factory().begin() as session:
        kit_store.upsert(integration_id, "message", "m-1", data, session=session)
        raise RuntimeError("cut off")
    assert rows(api, "SELECT id FROM webhook_deliveries") == []
    assert rows(api, "SELECT id FROM jobs WHERE type = 'webhooks.deliver'") == []


def test_other_jobs_get_a_turn(
    api: KeyApi,
    receiver: FakeReceiver,
    integration_id: str,
    webhook: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.jobs.worker import run_once
    from app.webhooks import deliver

    run_due()
    store(integration_id, *(f"m-{number}" for number in range(3)))
    monkeypatch.setattr(deliver, "TURN_SECONDS", -1.0)
    assert run_once()
    assert receiver.calls == 0
    monkeypatch.undo()
    run_due()
    assert receiver.calls == 3


def test_unexpected_error_is_tried_again(
    api: KeyApi,
    receiver: FakeReceiver,
    integration_id: str,
    webhook: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.webhooks import deliver

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("internal text")

    store(integration_id, "m-1")
    for step in ("_next", "post_bytes"):
        with monkeypatch.context() as patch:
            patch.setattr(deliver, step, fail)
            later(api)
        assert deliveries(api, webhook)[0]["last_error"].startswith("The event could not be sent.")
    later(api)
    assert receiver.calls == 1


def test_refused_addresses(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.settings import reset_settings_cache

    webhook = create(api, integration_id, receiver.url)
    monkeypatch.setenv("ALLOW_PRIVATE_WEBHOOKS", "false")
    reset_settings_cache()
    for url in (
        "http://93.184.216.34/made-up-token",
        "https://127.0.0.1/made-up-token",
        "https://10.0.0.1/made-up-token",
        "https://[::1]/made-up-token",
        "https://169.254.169.254/made-up-token",
        "ftp://93.184.216.34/made-up-token",
        "x",
    ):
        body = {"url": url, "resource_types": ["message"], "events": ["record.added"]}
        response = api.admin.post(path(integration_id), json=body, headers=api.csrf)
        assert response.status_code == 400, f"{url}: {response.text}"
        assert response.json()["error"]["code"] == "invalid_request"
        assert "made-up-token" not in response.text

    # It is checked again for every delivery. The receiver of the tests has a plain http address.
    store(integration_id, "m-1")
    run_due()
    assert receiver.calls == 0
    assert "https" in deliveries(api, webhook)[0]["last_error"]


def test_refused_bodies(api: KeyApi, receiver: FakeReceiver, integration_id: str) -> None:
    good = {"url": receiver.url, "resource_types": ["message"], "events": ["record.added"]}
    for change, status in (
        ({"resource_types": ["unknown"]}, 400),
        ({"resource_types": []}, 422),
        ({"events": []}, 422),
        ({"events": ["record.read"]}, 422),
    ):
        response = api.admin.post(path(integration_id), json={**good, **change}, headers=api.csrf)
        assert response.status_code == status, response.text
    with_key = api.admin.post(path(integration_id), json=good, headers={**api.csrf, "Idempotency-Key": "k"})
    assert with_key.status_code == 400  # the answer has a secret, which must not be stored
    assert api.admin.post(path(str(uuid.uuid4())), json=good, headers=api.csrf).status_code == 404


def test_secrets_are_not_shown_or_stored_in_the_clear(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any]
) -> None:
    receiver.status = 500
    store(integration_id, "m-1")
    run_due()
    shown = api.admin.get(path(integration_id)).text + str(deliveries(api, webhook))
    assert webhook["host"] == "127.0.0.1"
    tables = ("webhooks", "webhook_deliveries", "integration_secrets", "jobs", "api_call_log")
    stored = "".join(str(rows(api, f"SELECT * FROM {table}")) for table in tables)
    for secret in (webhook["secret"], "made-up-token"):
        assert secret not in shown + stored


def test_who_may_use_webhooks(api: KeyApi, receiver: FakeReceiver, integration_id: str) -> None:
    body = {"url": receiver.url, "resource_types": ["message"], "events": ["record.added"]}
    client = api.anonymous
    assert client.get(path(integration_id)).status_code == 401
    reader = bearer(api.create_key([integration_id], ("read",)))
    manager = bearer(api.create_key([integration_id], ("manage",)))
    stranger = bearer(api.create_key("extra", ("read", "manage")))

    created = client.post(path(integration_id), json=body, headers=manager)
    assert created.status_code == 201, created.text
    webhook = created.json()
    for headers in (reader, stranger):
        assert client.post(path(integration_id), json=body, headers=headers).status_code == 403
        assert client.delete(path(integration_id, webhook), headers=headers).status_code == 403
        assert client.patch(path(integration_id, webhook), json={"enabled": False}, headers=headers).status_code == 403
    assert client.get(path(integration_id), headers=reader).status_code == 200
    assert client.get(path(integration_id, webhook, "/deliveries"), headers=reader).status_code == 200
    for headers in (manager, stranger):
        assert client.get(path(integration_id), headers=headers).status_code == 403

    # The webhook of one integration cannot be reached through another.
    other = api.create_integration("demo")
    owner = bearer(api.create_key([other], ("read", "manage")))
    assert client.get(path(other, webhook, "/deliveries"), headers=owner).status_code == 404
    assert client.delete(path(other, webhook), headers=owner).status_code == 404
    assert client.delete(path(integration_id, webhook), headers=manager).status_code == 200


def test_delete(api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any]) -> None:
    left = create(api, integration_id, receiver.url)
    before = len(rows(api, "SELECT name FROM integration_secrets"))
    store(integration_id, "m-1")
    assert api.admin.delete(path(integration_id, webhook), headers=api.csrf).status_code == 200
    assert api.admin.delete(path(integration_id, webhook), headers=api.csrf).status_code == 404
    assert len(rows(api, "SELECT name FROM integration_secrets")) == before - 2
    run_due()
    assert receiver.calls == 1

    store(integration_id, "m-2")
    assert api.admin.delete(f"/api/integrations/{integration_id}", headers=api.csrf).status_code == 202
    run_due()
    assert receiver.calls == 1
    assert left["id"]
    for table in ("webhooks", "webhook_deliveries", "integration_secrets"):
        assert rows(api, f"SELECT * FROM {table}") == []


def test_old_deliveries_are_removed(
    api: KeyApi, receiver: FakeReceiver, integration_id: str, webhook: dict[str, Any]
) -> None:
    from app.jobs.retention import run_retention_job

    store(integration_id, "m-old", "m-new")
    run_due()
    receiver.status = 500
    store(integration_id, "m-waits")
    run_due()
    with psycopg.connect(api.database_url) as connection:
        connection.execute(
            "UPDATE webhook_deliveries SET occurred_at = now() - interval '8 days' WHERE external_id <> 'm-new'"
        )
    run_retention_job({})
    assert {item["external_id"] for item in deliveries(api, webhook)} == {"m-new", "m-waits"}
    api.admin.patch(path(integration_id, webhook), json={"enabled": False}, headers=api.csrf)
    run_retention_job({})
    assert {item["external_id"] for item in deliveries(api, webhook)} == {"m-new"}


def test_api_docs_explain_the_signature(api: KeyApi) -> None:
    document = api.anonymous.get("/openapi.json").json()
    text = document["paths"]["/api/integrations/{integration_id}/webhooks"]["post"]["description"]
    for part in ("webhook-id", "webhook-timestamp", "webhook-signature", "HMAC-SHA256", "is_genuine"):
        assert part in text
