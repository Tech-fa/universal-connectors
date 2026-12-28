from __future__ import annotations

import hmac
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from key_auth import KeyApi, bearer, running_key_api

MANAGEMENT = "/api/connectors"
CONNECTOR = "/demo-integration/some-id/ping"


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    with running_key_api(postgres_database) as running:
        yield running


def _assert_401(response: Any, code: str) -> None:
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == code
    assert response.json()["error"]["message"]


def test_bearer_and_header(api: KeyApi) -> None:
    key = api.create_key()
    assert api.last_used_at(key["id"]) is None

    assert api.anonymous.get(MANAGEMENT, headers=bearer(key)).status_code == 200
    first = api.last_used_at(key["id"])
    assert first is not None

    assert api.anonymous.get(MANAGEMENT, headers={"X-API-Key": key["key"]}).status_code == 200
    second = api.last_used_at(key["id"])
    assert second is not None and second > first

    lowercase = {"Authorization": f"bearer {key['key']}"}
    assert api.anonymous.get(MANAGEMENT, headers=lowercase).status_code == 200


@pytest.mark.parametrize("path", [MANAGEMENT, CONNECTOR])
def test_401_codes(api: KeyApi, path: str) -> None:
    past = datetime.now(timezone.utc) - timedelta(seconds=1)
    client = api.anonymous

    _assert_401(client.get(path), "invalid_api_key")

    key = api.create_key()
    wrong_secret = key["key"][:12] + "A" * 32
    unknown_prefix = "ck_AAAAAAAA_" + "A" * 32
    for value in ("", "nonsense", wrong_secret, unknown_prefix):
        _assert_401(client.get(path, headers={"X-API-Key": value}), "invalid_api_key")
        _assert_401(client.get(path, headers={"Authorization": f"Bearer {value}"}), "invalid_api_key")
    assert api.last_used_at(key["id"]) is None

    expired = api.create_key()
    api.set_column(expired["id"], "expires_at", past)
    _assert_401(client.get(path, headers=bearer(expired)), "expired_api_key")

    revoked = api.create_key()
    url = f"/api/keys/{revoked['id']}/revoke"
    assert api.admin.post(url, headers=api.csrf).status_code == 200
    _assert_401(client.get(path, headers=bearer(revoked)), "revoked_api_key")

    rotated = api.create_key()
    api.set_column(rotated["id"], "grace_until", past)
    _assert_401(client.get(path, headers=bearer(rotated)), "revoked_api_key")

    # The state of a key is told only to a caller who has the whole key.
    guess = {"X-API-Key": revoked["key"][:12] + "A" * 32}
    _assert_401(client.get(path, headers=guess), "invalid_api_key")

    for failed in (expired, revoked, rotated):
        assert api.last_used_at(failed["id"]) is None


def test_prefix_with_underscore(api: KeyApi, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api_keys import service

    full_key = "ck_a_b-c_d__" + "_x" * 16
    material = (full_key, full_key[3:11], service.hash_key(full_key))
    monkeypatch.setattr(service, "generate_key_material", lambda: material)
    key = api.create_key()
    assert key["key"] == full_key
    assert api.anonymous.get(MANAGEMENT, headers=bearer(key)).status_code == 200


def test_session_and_key_together(api: KeyApi) -> None:
    # The session still works by itself, and still needs its CSRF token.
    assert api.admin.get(MANAGEMENT).status_code == 200
    body = {"connector_slug": "demo", "settings": {}}
    assert api.admin.post("/api/integrations", json=body).status_code == 403
    # It does not open connector endpoints.
    _assert_401(api.admin.get(CONNECTOR), "invalid_api_key")

    # A key that was sent is never replaced by the session.
    bad = {"X-API-Key": "nonsense"}
    _assert_401(api.admin.get(MANAGEMENT, headers=bad), "invalid_api_key")
    read_only = api.create_key()
    limited = api.admin.post("/api/integrations", json=body, headers={**api.csrf, **bearer(read_only)})
    assert limited.json()["error"]["code"] == "scope_missing"


def test_public_endpoints_need_no_key(api: KeyApi) -> None:
    assert api.anonymous.get("/api/health").status_code == 200
    assert api.anonymous.get("/api/auth/session").status_code == 200


def test_constant_time(api: KeyApi, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api_keys.service import hash_key

    calls: list[tuple[Any, Any]] = []
    real = hmac.compare_digest

    def spy(left: Any, right: Any) -> bool:
        calls.append((left, right))
        return bool(real(left, right))

    monkeypatch.setattr(hmac, "compare_digest", spy)
    key = api.create_key()
    calls.clear()
    response = api.anonymous.get(MANAGEMENT, headers=bearer(key))
    assert response.status_code == 200, response.text
    assert len(calls) == 1
    assert calls[0][0] == hash_key(key["key"])
    assert calls[0][1] != "0" * 64
