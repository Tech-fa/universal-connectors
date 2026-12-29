from __future__ import annotations

import time
from typing import Any

import psycopg

from gmail.test_backfill import make_message
from gmail.test_watch import (
    EMAIL,
    START,
    SUBSCRIPTION_FULL,
    WAIT_SECONDS,
    FakeClock,
    _add_mail,
    _arm_pubsub,
    _connect,
    _live_ids,
    _pubsub_settings,
    _runs,
    _wait_backfill,
)
from gmail.test_watch import api as api
from gmail.test_watch import clock as clock
from gmail.test_watch import google as google


def _ids(api: Any, integration_id: str) -> list[str]:
    return sorted(_live_ids(api, integration_id))


def _assert_once(api: Any, integration_id: str, *message_ids: str) -> None:
    live = _ids(api, integration_id)
    for message_id in message_ids:
        assert live.count(message_id) == 1, live
    assert set(message_ids) <= set(live)


def _live_threads(api: Any, integration_id: str) -> set[str]:
    with psycopg.connect(api.database_url) as connection:
        rows = connection.execute(
            """
            SELECT external_id FROM records
            WHERE integration_id = %s AND resource_type = 'gmail.thread' AND deleted_at IS NULL
            """,
            (integration_id,),
        ).fetchall()
    return {str(row[0]) for row in rows}


def _wait_idle(api: Any, integration_id: str) -> None:
    deadline = time.time() + WAIT_SECONDS
    last: list[dict[str, Any]] = []
    while time.time() < deadline:
        last = _runs(api, integration_id)
        if not any(row["status"] in {"queued", "running"} for row in last):
            return
        time.sleep(0.1)
    raise AssertionError(f"wanted no queued or running sync; last={last}")


def _wait_failed_sync(api: Any, integration_id: str, step: str) -> None:
    deadline = time.time() + WAIT_SECONDS
    last: list[dict[str, Any]] = []
    while time.time() < deadline:
        last = _runs(api, integration_id)
        if any(row["status"] == "failed" and row["error"] == f"crash at {step}" for row in last):
            return
        time.sleep(0.1)
    raise AssertionError(f"wanted a failed gmail.sync; last={last}")


def _run_retries_now(api: Any) -> None:
    with psycopg.connect(api.database_url) as connection:
        connection.execute("UPDATE jobs SET run_at = NOW() WHERE status = 'queued'")
        connection.commit()


def _wait_message(api: Any, integration_id: str, message_id: str, clock: FakeClock) -> None:
    from app.connectors.gmail import watch

    deadline = time.time() + WAIT_SECONDS
    while time.time() < deadline:
        if message_id in _live_ids(api, integration_id):
            return
        watch.tick(clock.now)
        time.sleep(0.1)
    raise AssertionError(f"wanted stored message {message_id}; have={_live_ids(api, integration_id)}")


def test_crash_and_repeat(api: Any, google: Any, clock: FakeClock) -> None:
    from app.connectors.gmail import pubsub, sync, watch
    from app.jobs.worker import start_worker, stop_worker

    first = make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=START)
    google.mailbox = [first]
    google.history_id = "4000"
    google.history = []
    _arm_pubsub(google)
    headers, integration_id = _connect(api, google, _pubsub_settings())
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)
    _wait_idle(api, integration_id)

    cases = (
        ("after_pull", "m-pull", "4001"),
        ("after_queue", "m-queue", "4002"),
        ("after_ack", "m-ack", "4003"),
        ("during_sync", "m-sync", "4004"),
        ("before_commit", "m-before", "4005"),
        ("after_commit", "m-after", "4006"),
    )
    sync_steps = {"during_sync", "before_commit", "after_commit"}
    kept = ["m-old"]
    for step, message_id, history_id in cases:
        _add_mail(google, message_id, history_id)
        google.publish(SUBSCRIPTION_FULL, EMAIL, history_id)
        if step in sync_steps:
            sync.crash_at = step
            watch.tick(clock.now)
            _wait_failed_sync(api, integration_id, step)
            sync.crash_at = None
            stop_worker()
            start_worker()
            _run_retries_now(api)
        else:
            pubsub.crash_at = step
            try:
                watch.tick(clock.now)
            except RuntimeError as exc:
                assert "crash at" in str(exc)
            pubsub.crash_at = None
        watch.tick(clock.now)
        _wait_message(api, integration_id, message_id, clock)
        _wait_idle(api, integration_id)
        kept.append(message_id)
        _assert_once(api, integration_id, *kept)
        assert f"thr-{message_id}" in _live_threads(api, integration_id)

    google.publish(SUBSCRIPTION_FULL, EMAIL, "4006")
    google.publish(SUBSCRIPTION_FULL, EMAIL, "4006")
    google.publish(SUBSCRIPTION_FULL, "nobody@gmail.com", "4006")
    watch.tick(clock.now)
    watch.tick(clock.now)
    time.sleep(0.4)
    _assert_once(api, integration_id, *kept)

    google.watch_error = {"status": 500, "error": {"code": 500, "message": "renew failed"}}
    clock.advance(days=1)
    watch.tick(clock.now)
    clock.advance(hours=1)
    listed = api.anonymous.get("/api/integrations", headers=headers)
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    match = next(item for item in items if item["id"] == integration_id)
    warnings = (match.get("last_test") or {}).get("warnings") or []
    text = f"{match.get('last_error') or ''} {' '.join(str(item) for item in warnings)}"
    assert "watch" in text.lower() or "poll" in text.lower()


def test_failed_resync_keeps_polling(api: Any, google: Any, clock: FakeClock) -> None:
    """A resync that stops part way must not lose mail or end polling."""
    from app.connectors.gmail import pubsub, sync, watch

    google.mailbox = [make_message("m-old", thread_id="thr-old", subject="Old", labels=["INBOX"], when=START)]
    google.history_id = "8000"
    google.history = []
    _headers, integration_id = _connect(api, google)
    _wait_backfill(api, integration_id)
    watch.tick(clock.now)
    _add_mail(google, "m-late", "8001")
    google.history_too_old = True
    sync.crash_at = "resync"
    try:
        clock.advance(minutes=1)
        watch.tick(clock.now)
        _wait_failed_sync(api, integration_id, "resync")
    finally:
        sync.crash_at = None
    assert pubsub.backfill_ready(integration_id)
    _run_retries_now(api)
    _wait_message(api, integration_id, "m-late", clock)
    _wait_idle(api, integration_id)
    _assert_once(api, integration_id, "m-old", "m-late")
    assert "thr-m-late" in _live_threads(api, integration_id)
