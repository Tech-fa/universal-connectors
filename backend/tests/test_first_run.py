from __future__ import annotations

from collections.abc import Callable
from itertools import permutations
from typing import Any

import psycopg
import pytest
from key_auth import KeyApi, bearer, running_key_api

STEPS = ("public_url", "integration", "api_key", "first_call")
# A call needs a key, so the call comes after the key in every order that is possible.
ORDERS = [order for order in permutations(STEPS) if order.index("api_key") < order.index("first_call")]


def read(api: KeyApi) -> dict[str, Any]:
    response = api.admin.get("/api/first-run")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert [step["name"] for step in body["steps"]] == list(STEPS)
    assert body["done"] == all(step["done"] for step in body["steps"])
    return body


def ticked(api: KeyApi) -> set[str]:
    return {step["name"] for step in read(api)["steps"] if step["done"]}


def execute(api: KeyApi, statement: str) -> None:
    with psycopg.connect(api.database_url) as connection:
        connection.execute(statement)


@pytest.mark.parametrize("order", ORDERS, ids="-".join)
def test_steps(postgres_database: str, monkeypatch: pytest.MonkeyPatch, order: tuple[str, ...]) -> None:
    with running_key_api(postgres_database) as api:
        keys: list[dict[str, Any]] = []

        def set_public_url() -> None:
            monkeypatch.setenv("PUBLIC_URL", "https://connectors.example.com")

        def call() -> None:
            response = api.anonymous.get("/api/connectors", headers=bearer(keys[0]))
            assert response.status_code == 200, response.text

        actions: dict[str, Callable[[], object]] = {
            "public_url": set_public_url,
            "integration": lambda: api.create_integration("demo"),
            "api_key": lambda: keys.append(api.create_key()),
            "first_call": call,
        }
        assert ticked(api) == set()
        for number, step in enumerate(order, start=1):
            actions[step]()
            assert ticked(api) == set(order[:number])
        assert read(api)["done"] is True


def test_what_does_not_tick_a_step(postgres_database: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with running_key_api(postgres_database) as api:
        for local in ("http://localhost:8000", "http://127.0.0.1:8000", "http://LOCALHOST"):
            monkeypatch.setenv("PUBLIC_URL", local)
            assert ticked(api) == set()

        draft = api.admin.post(
            "/api/integrations", json={"connector_slug": "demo", "settings": {}, "draft": True}, headers=api.csrf
        )
        assert draft.status_code == 200, draft.text
        assert ticked(api) == set()

        # Calls of the web app, and a call that a key was refused, are not a first call.
        limited = api.create_key("demo")
        assert api.anonymous.get("/api/call-log", headers=bearer(limited)).status_code == 403
        assert ticked(api) == {"api_key"}


def test_done_steps_stay_done(postgres_database: str) -> None:
    with running_key_api(postgres_database) as api:
        integration_id = api.create_integration("demo")
        key = api.create_key()
        assert api.anonymous.get("/api/connectors", headers=bearer(key)).status_code == 200
        done = {"integration", "api_key", "first_call"}
        assert ticked(api) == done

        # The log is cleared after 30 days, the key is revoked and the integration is paused.
        execute(api, "DELETE FROM api_call_log")
        for path in (f"/api/keys/{key['id']}/revoke", f"/api/integrations/{integration_id}/pause"):
            assert api.admin.post(path, headers=api.csrf).status_code == 200
        assert ticked(api) == done


def test_integration_for_the_first_call(postgres_database: str) -> None:
    with running_key_api(postgres_database) as api:
        assert read(api)["integration"] is None
        first, second = api.create_integration("demo"), api.create_integration("extra")
        assert read(api)["integration"] == {"id": first, "connector_slug": "demo"}
        # A paused integration answers calls with 409.
        assert api.admin.post(f"/api/integrations/{first}/pause", headers=api.csrf).status_code == 200
        assert read(api)["integration"] == {"id": second, "connector_slug": "extra"}


def test_dismiss_is_saved_for_the_install(postgres_database: str) -> None:
    with running_key_api(postgres_database) as api:
        assert read(api)["dismissed"] is False
        reader = bearer(api.create_key("all", ("read",)))
        assert api.anonymous.post("/api/first-run/dismiss", headers=reader).status_code == 403
        assert read(api)["dismissed"] is False

        for _ in range(2):
            response = api.admin.post("/api/first-run/dismiss", headers=api.csrf)
            assert response.status_code == 200, response.text
            assert response.json()["dismissed"] is True
        # Another caller sees it too, and the steps still say what is true.
        seen = api.anonymous.get("/api/first-run", headers=reader).json()
        assert seen["dismissed"] is True
        assert ticked(api) == {"api_key", "first_call"}


def test_needs_reach_to_everything(postgres_database: str) -> None:
    with running_key_api(postgres_database) as api:
        assert api.anonymous.get("/api/first-run").status_code == 401
        limited = bearer(api.create_key("demo"))
        assert api.anonymous.get("/api/first-run", headers=limited).status_code == 403
