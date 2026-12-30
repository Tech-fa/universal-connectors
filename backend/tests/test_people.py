from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from key_auth import KeyApi, bearer, running_key_api

from conftest import admin_environ, sign_in

PASSWORD = "sams-own-password"
SAM = "sam@example.com"
CONNECTORS_BIN = Path(sys.executable).with_name("connectors")


@pytest.fixture
def api(postgres_database: str) -> Iterator[KeyApi]:
    from app.auth.rate_limit import reset_rate_limit

    reset_rate_limit()
    with running_key_api(postgres_database) as running:
        yield running
    reset_rate_limit()


class Person:
    """A browser of its own, signed in with the answer of a sign-in or join."""

    def __init__(self, client: TestClient, answer: Any) -> None:
        assert answer.status_code == 200, answer.text
        self.client = client
        self.email = answer.json()["email"]
        self.csrf = {"X-CSRF-Token": answer.json()["csrf_token"]}

    def signed_in(self) -> bool:
        signed_in: bool = self.client.get("/api/auth/session").json()["signed_in"]
        return signed_in


def browser() -> TestClient:
    from app.main import app

    return TestClient(app)


def invite(api: KeyApi, email: str = SAM) -> str:
    """Invite a person and return the token of the link."""

    response = api.admin.post("/api/people/invites", json={"email": email}, headers=api.csrf)
    assert response.status_code == 201, response.text
    link: str = response.json()["link"]
    return link.partition("#")[2]


def join(token: str, password: str = PASSWORD) -> Person:
    client = browser()
    return Person(client, client.post("/api/auth/accept-invite", json={"token": token, "password": password}))


def signing_in(email: str, password: str) -> Any:
    client = browser()
    return client, client.post("/api/auth/sign-in", json={"email": email, "password": password})


def people(api: KeyApi) -> dict[str, dict[str, Any]]:
    return {item["email"]: item for item in api.admin.get("/api/people").json()["items"]}


def invites(api: KeyApi) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = api.admin.get("/api/people/invites").json()["items"]
    return items


def refused(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


def sql(api: KeyApi, statement: str, *values: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(api.database_url) as connection:
        cursor = connection.execute(statement, values)
        return cursor.fetchall() if cursor.description else []


def admin_email(api: KeyApi) -> str:
    email: str = api.admin.get("/api/auth/session").json()["email"]
    return email


def test_two_people_sign_in_with_their_own_accounts(api: KeyApi) -> None:
    created = api.admin.post("/api/people/invites", json={"email": "  Sam@Example.com "}, headers=api.csrf).json()
    assert created["link"].startswith(os.environ["PUBLIC_URL"].rstrip("/") + "/invite#")
    assert (created["email"], created["status"], created["invited_by"]) == (SAM, "pending", admin_email(api))
    lifetime = datetime.fromisoformat(created["expires_at"]) - datetime.fromisoformat(created["created_at"])
    assert lifetime == timedelta(days=7)
    assert SAM not in people(api)
    token = created["link"].partition("#")[2]

    opened = browser().post("/api/auth/invite", json={"token": token})
    assert opened.json() == {"email": SAM, "expires_at": created["expires_at"]}

    sam = join(token)
    assert sam.email == SAM and sam.signed_in()
    assert invites(api) == []

    client, answer = signing_in("SAM@example.com", PASSWORD)
    assert Person(client, answer).signed_in()
    assert api.admin.get("/api/auth/session").json()["email"] != SAM
    listed = people(api)
    assert list(listed) == [admin_email(api), SAM]
    assert [person["is_you"] for person in listed.values()] == [True, False]


def test_a_link_is_not_shown_again_or_stored(api: KeyApi) -> None:
    token = invite(api)
    [listed] = invites(api)
    assert "link" not in listed and token not in str(listed)
    assert token not in str(sql(api, "SELECT * FROM invites"))
    kept = api.admin.post(
        "/api/people/invites", json={"email": "x@example.com"}, headers={**api.csrf, "Idempotency-Key": "k"}
    )
    assert refused(kept) == (400, "invalid_request")


def test_used_expired_changed_and_cancelled_links_are_refused(api: KeyApi) -> None:
    used = invite(api)
    join(used)
    expired = invite(api, "late@example.com")
    now = datetime.now(timezone.utc)
    sql(api, "UPDATE invites SET expires_at = %s WHERE email = 'late@example.com'", now - timedelta(seconds=1))
    good = invite(api, "good@example.com")
    changed = ("A" if good[0] != "A" else "B") + good[1:]
    replaced = invite(api, "twice@example.com")
    latest = invite(api, "twice@example.com")
    cancelled = invite(api, "cancelled@example.com")
    [row] = [item for item in invites(api) if item["email"] == "cancelled@example.com"]
    assert api.admin.delete(f"/api/people/invites/{row['id']}", headers=api.csrf).json() == {"cancelled": True}
    again = api.admin.delete(f"/api/people/invites/{row['id']}", headers=api.csrf)
    assert refused(again) == (404, "not_found")

    client = browser()
    before = len(people(api))
    for token in (used, expired, changed, replaced, cancelled, good[:-1], "nope"):
        for path in ("/api/auth/invite", "/api/auth/accept-invite"):
            answer = client.post(path, json={"token": token, "password": PASSWORD})
            assert refused(answer) == (400, "invalid_invite"), token
            assert token == "nope" or token not in answer.text
    assert len(people(api)) == before
    assert not client.cookies.get("uc_session")
    assert {item["email"]: item["status"] for item in invites(api)}["late@example.com"] == "expired"
    assert join(good).signed_in() and join(latest).signed_in()


def test_the_token_of_a_link_stays_out_of_the_log(api: KeyApi) -> None:
    from app.db import get_session_factory
    from app.logging import bind_request, clear_context, redact_text
    from app.people.service import find_invite

    token = invite(api)
    bind_request("test")
    try:
        with get_session_factory()() as db:
            assert find_invite(db, token).email == SAM
        assert redact_text(f"failed for {token}") == "failed for [redacted]"
    finally:
        clear_context()


def test_one_link_makes_one_account(api: KeyApi) -> None:
    token = invite(api)
    statuses: list[int] = []

    def use() -> None:
        answer = api.admin.post("/api/auth/accept-invite", json={"token": token, "password": PASSWORD})
        statuses.append(answer.status_code)

    threads = [threading.Thread(target=use) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [200, 400, 400, 400]
    assert sql(api, "SELECT count(*) FROM users") == [(2,)]


def test_an_invite_needs_a_new_and_real_email(api: KeyApi) -> None:
    for wrong in ("sam", "@example.com", "sam@", "a b@example.com", "a@b@c", "sam@exa\x00mple", "s" * 320 + "@e.co"):
        answer = api.admin.post("/api/people/invites", json={"email": wrong}, headers=api.csrf)
        assert refused(answer) == (400, "invalid_request"), wrong
    taken = api.admin.post("/api/people/invites", json={"email": admin_email(api).upper()}, headers=api.csrf)
    assert refused(taken) == (409, "conflict")
    assert invites(api) == []


def test_only_a_signed_in_person_manages_people(api: KeyApi) -> None:
    key = bearer(api.create_key("all", ("read", "write", "manage")))
    me = people(api)[admin_email(api)]["id"]
    token = invite(api)
    [open_invite] = invites(api)
    anonymous = browser()
    calls: tuple[tuple[str, str, dict[str, Any]], ...] = (
        ("GET", "/api/people", {}),
        ("GET", "/api/people/invites", {}),
        ("POST", "/api/people/invites", {"email": "bot@example.com"}),
        ("DELETE", f"/api/people/invites/{open_invite['id']}", {}),
        ("DELETE", f"/api/people/{me}", {}),
        ("POST", "/api/auth/password", {"current_password": "a", "new_password": "b"}),
    )
    for method, path, body in calls:
        assert refused(anonymous.request(method, path, json=body)) == (401, "invalid_api_key"), path
        assert refused(anonymous.request(method, path, json=body, headers=key)) == (403, "forbidden"), path
        if method != "GET":
            assert refused(api.admin.request(method, path, json=body)) == (403, "invalid_csrf_token"), path
    with_key = anonymous.post("/api/auth/accept-invite", json={"token": token, "password": "x"}, headers=key)
    assert refused(with_key) == (403, "forbidden")
    assert len(people(api)) == 1 and len(invites(api)) == 1


def test_removing_a_person_ends_everything_of_theirs(api: KeyApi) -> None:
    from app.auth.service import utcnow

    sam = join(invite(api))
    client, answer = signing_in(SAM, PASSWORD)
    second = Person(client, answer)
    scopes = {"integrations": "all", "permissions": ["read"]}

    def key(**more: Any) -> dict[str, Any]:
        made = sam.client.post("/api/keys", json={"name": "k", "scopes": scopes, **more}, headers=sam.csrf)
        created: dict[str, Any] = made.json()
        return created

    working, graceful, revoked, expired, replaced = key(), key(), key(), key(), key()
    api.set_column(graceful["id"], "grace_until", utcnow() + timedelta(days=1))
    api.set_column(replaced["id"], "grace_until", utcnow() - timedelta(days=1))
    api.set_column(expired["id"], "expires_at", utcnow() - timedelta(days=1))
    sam.client.post(f"/api/keys/{revoked['id']}/revoke", headers=sam.csrf)
    own = api.create_key()
    by_sam = sam.client.post("/api/people/invites", json={"email": "friend@example.com"}, headers=sam.csrf).json()
    invite(api, "other@example.com")

    # What the page says before the removal is confirmed.
    person = people(api)[SAM]
    assert person["active_api_keys"] == 2
    assert people(api)[admin_email(api)]["active_api_keys"] == 1

    assert browser().get("/api/connectors", headers=bearer(working)).status_code == 200
    removed = api.admin.delete(f"/api/people/{person['id']}", headers=api.csrf)
    assert removed.json() == {"removed": True, "stopped_api_keys": 2}

    assert not sam.signed_in() and not second.signed_in()
    assert refused(sam.client.get("/api/people")) == (401, "invalid_api_key")
    for stopped in (working, graceful):
        assert refused(browser().get("/api/connectors", headers=bearer(stopped))) == (401, "invalid_api_key")
    assert browser().get("/api/connectors", headers=bearer(own)).status_code == 200
    assert refused(signing_in(SAM, PASSWORD)[1]) == (401, "invalid_credentials")
    token = by_sam["link"].partition("#")[2]
    assert refused(browser().post("/api/auth/invite", json={"token": token})) == (400, "invalid_invite")
    assert [item["email"] for item in invites(api)] == ["other@example.com"]
    assert api.admin.get("/api/auth/session").json()["signed_in"]

    gone = api.admin.delete(f"/api/people/{person['id']}", headers=api.csrf)
    assert refused(gone) == (404, "person_not_found")
    # The same email can be invited again.
    assert join(invite(api)).signed_in()


def test_the_last_admin_stays(api: KeyApi) -> None:
    me = people(api)[admin_email(api)]["id"]
    last = api.admin.delete(f"/api/people/{me}", headers=api.csrf)
    assert refused(last) == (409, "last_admin")
    assert api.admin.get("/api/people").status_code == 200

    sam = join(invite(api))
    left = api.admin.delete(f"/api/people/{me}", headers=api.csrf)
    assert left.status_code == 200
    assert 'uc_session=""' in left.headers["set-cookie"]
    [only] = sam.client.get("/api/people").json()["items"]
    assert only["email"] == SAM
    assert refused(sam.client.delete(f"/api/people/{only['id']}", headers=sam.csrf)) == (409, "last_admin")


def test_two_admins_cannot_remove_each_other(api: KeyApi) -> None:
    sam = join(invite(api))
    ids = {email: person["id"] for email, person in people(api).items()}
    me = admin_email(api)
    statuses: list[int] = []
    barrier = threading.Barrier(2)

    def remove(client: TestClient, csrf: dict[str, str], target: str) -> None:
        # All requests go through the app of ``api.admin``, each with its own cookie.
        headers = {**csrf, "Cookie": f"uc_session={client.cookies.get('uc_session')}"}
        barrier.wait()
        statuses.append(TestClient(client.app).delete(f"/api/people/{target}", headers=headers).status_code)

    threads = [
        threading.Thread(target=remove, args=(api.admin, api.csrf, ids[SAM])),
        threading.Thread(target=remove, args=(sam.client, sam.csrf, ids[me])),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [200, 401]
    assert sql(api, "SELECT count(*) FROM users") == [(1,)]


def test_a_removed_person_cannot_finish_a_waiting_call(api: KeyApi) -> None:
    """The caller is checked again after the lock, when their session was still good before it."""

    from app.db import get_session_factory
    from app.errors import ApiError
    from app.people.service import create_invite, remove_person

    join(invite(api))
    target = uuid.UUID(people(api)[SAM]["id"])
    gone = uuid.uuid4()
    with get_session_factory()() as db, pytest.raises(ApiError) as error:
        remove_person(db, removed_by=gone, user_id=target)
    assert error.value.code == "invalid_api_key"
    with get_session_factory()() as db, pytest.raises(ApiError) as error:
        create_invite(db, invited_by=gone, email="x@example.com")
    assert error.value.code == "invalid_api_key"


def finish_during_removal(api: KeyApi, email: str, work: Callable[[], Any]) -> Any:
    """Run ``work`` while the person is being removed: it starts before the account is gone and ends after."""

    results: list[Any] = []
    failures: list[BaseException] = []

    def run() -> None:
        try:
            results.append(work())
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run)
    waiting = "SELECT count(*) FROM pg_locks WHERE relation = 'users'::regclass AND NOT granted"
    with psycopg.connect(api.database_url) as removal:
        removal.execute("LOCK TABLE users IN EXCLUSIVE MODE")
        thread.start()
        deadline = time.monotonic() + 10
        while sql(api, waiting) == [(0,)]:
            assert time.monotonic() < deadline and thread.is_alive(), "the call did not wait for the removal"
            time.sleep(0.02)
        removal.execute("DELETE FROM users WHERE email = %s", (email,))
    thread.join(timeout=10)
    if failures:
        raise failures[0]
    return results[0]


@pytest.mark.parametrize("call", ["create", "rotate"])
def test_no_api_key_is_made_during_a_removal(api: KeyApi, call: str) -> None:
    sam = join(invite(api))
    body: dict[str, Any] = {"name": "k", "scopes": {"integrations": "all", "permissions": ["read"]}}
    key = sam.client.post("/api/keys", json=body, headers=sam.csrf).json()
    path = "/api/keys"
    if call == "rotate":
        path, body = f"/api/keys/{key['id']}/rotate", {"grace_days": 1}
    headers = {**sam.csrf, "Cookie": f"uc_session={sam.client.cookies.get('uc_session')}"}
    answer = finish_during_removal(api, SAM, lambda: api.anonymous.post(path, json=body, headers=headers))
    assert refused(answer) == (401, "invalid_api_key")
    assert sql(api, "SELECT count(*) FROM api_keys") == [(0,)]


def test_no_connection_starts_during_a_removal(api: KeyApi, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import oauth
    from app.connectors.base import OAuthConfig
    from app.errors import ApiError

    join(invite(api))
    user_id = uuid.UUID(people(api)[SAM]["id"])
    integration_id = uuid.UUID(api.create_integration("demo"))
    config = OAuthConfig(
        authorize_url="https://provider.example/a", token_url="https://provider.example/t", scopes=("read",),
        client_id_field="account_name", client_secret_field="api_token",
    )
    monkeypatch.setattr(oauth, "get_enabled", lambda _slug: SimpleNamespace(oauth=config))
    monkeypatch.setattr(oauth, "oauth_config", lambda _connector: config)
    with pytest.raises(ApiError) as error:
        finish_during_removal(api, SAM, lambda: oauth.start_connect(integration_id, user_id))
    assert error.value.code == "invalid_api_key"


def test_changing_the_password(api: KeyApi) -> None:
    sam = join(invite(api))
    client, answer = signing_in(SAM, PASSWORD)
    other = Person(client, answer)
    key = sam.client.post(
        "/api/keys",
        json={"name": "k", "scopes": {"integrations": "all", "permissions": ["read"]}},
        headers=sam.csrf,
    ).json()

    body = {"current_password": "wrong", "new_password": "sams-new-password"}
    wrong = sam.client.post("/api/auth/password", json=body, headers=sam.csrf)
    assert refused(wrong) == (401, "invalid_credentials")
    assert "current password" in wrong.json()["error"]["message"]
    assert other.signed_in()

    body["current_password"] = PASSWORD
    changed = sam.client.post("/api/auth/password", json=body, headers=sam.csrf)
    assert changed.json() == {"changed": True, "ended_sessions": 1}
    assert sam.signed_in() and not other.signed_in()
    assert api.admin.get("/api/auth/session").json()["signed_in"]
    assert refused(signing_in(SAM, PASSWORD)[1]) == (401, "invalid_credentials")
    assert signing_in(SAM, "sams-new-password")[1].status_code == 200
    assert browser().get("/api/connectors", headers=bearer(key)).status_code == 200


def test_guessing_the_current_password_is_limited(api: KeyApi) -> None:
    sam = join(invite(api))
    body = {"current_password": "wrong", "new_password": "n"}
    answers = [sam.client.post("/api/auth/password", json=body, headers=sam.csrf) for _ in range(6)]
    assert [answer.status_code for answer in answers] == [401] * 5 + [429]
    body["current_password"] = PASSWORD
    assert sam.client.post("/api/auth/password", json=body, headers=sam.csrf).status_code == 429


def test_a_sign_in_with_the_old_password_does_not_survive_the_change(
    api: KeyApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The password changes after it was checked and before the session is made."""

    from app.auth.service import authenticate

    sam = join(invite(api))

    def slow(email: str, password: str) -> Any:
        user = authenticate(email, password)
        body = {"current_password": PASSWORD, "new_password": "sams-new-password"}
        assert sam.client.post("/api/auth/password", json=body, headers=sam.csrf).status_code == 200
        return user

    monkeypatch.setattr("app.auth.routes.authenticate", slow)
    assert refused(signing_in(SAM, PASSWORD)[1]) == (401, "invalid_credentials")
    assert sql(api, "SELECT count(*) FROM sessions s JOIN users u ON u.id = s.user_id WHERE email = %s", SAM) == [(1,)]


def test_sessions_end_after_seven_days(api: KeyApi) -> None:
    client, answer = signing_in(admin_email(api), admin_environ()["ADMIN_PASSWORD"])
    assert "Max-Age=604800" in answer.headers["set-cookie"]
    person = Person(client, answer)
    token = client.cookies.get("uc_session")
    [(created, expires)] = sql(api, "SELECT created_at, expires_at FROM sessions WHERE token = %s", token)
    assert expires - created == timedelta(days=7)
    assert person.signed_in()

    now = datetime.now(timezone.utc)
    sql(api, "UPDATE sessions SET expires_at = %s WHERE token = %s", now - timedelta(seconds=1), token)
    assert not person.signed_in()
    assert refused(client.get("/api/people")) == (401, "invalid_api_key")
    assert api.admin.get("/api/auth/session").json()["signed_in"]

    # The next sign-in of anyone clears old rows away, and only those.
    sign_in(browser())
    assert sql(api, "SELECT count(*) FROM sessions WHERE token = %s", token) == [(0,)]
    assert api.admin.get("/api/auth/session").json()["signed_in"]


def reset(api: KeyApi, email: str, typed: str, encoding: str = "utf-8") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": api.database_url}
    command = [str(CONNECTORS_BIN), "reset-password", email]
    return subprocess.run(command, input=typed, env=env, capture_output=True, encoding=encoding, timeout=60)


def test_reset_password_command(api: KeyApi) -> None:
    sam = join(invite(api))
    unknown = reset(api, "who@example.com", "x\n")
    assert unknown.returncode == 1
    assert SAM in unknown.stderr and admin_email(api) in unknown.stderr
    empty = reset(api, SAM, "\n")
    assert (empty.returncode, empty.stderr) == (1, "The password is empty. Nothing was changed.\n")
    latin = reset(api, SAM, "caf\u00e9\n", encoding="latin-1")
    assert (latin.returncode, latin.stderr) == (1, "The password is not valid UTF-8 text. Nothing was changed.\n")
    assert sam.signed_in() and signing_in(SAM, PASSWORD)[1].status_code == 200

    done = reset(api, " Sam@example.com ", "a new pass \n")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == "Password changed. Sessions ended: 2"
    assert "a new pass" not in done.stdout + done.stderr
    assert not sam.signed_in()
    assert api.admin.get("/api/auth/session").json()["signed_in"]
    assert refused(signing_in(SAM, PASSWORD)[1]) == (401, "invalid_credentials")
    assert signing_in(SAM, "a new pass ")[1].status_code == 200


def test_typed_passwords_must_match(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import cli

    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    typed = iter(["one", "two", "same", "same"])
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(typed))
    with pytest.raises(cli.ResetRefused, match="not the same"):
        cli._read_new_password()
    assert cli._read_new_password() == "same"


def test_upgrade_keeps_people_signed_in(postgres_database: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from alembic import command

    from app.db import alembic_config
    from app.settings import reset_settings_cache
    from conftest import reset_database

    for name, value in {**admin_environ(), "DATABASE_URL": postgres_database}.items():
        monkeypatch.setenv(name, value)
    reset_settings_cache()
    reset_database(postgres_database)
    config = alembic_config(postgres_database)
    command.upgrade(config, "0016_first_run")
    with psycopg.connect(postgres_database) as connection:
        connection.execute(
            "INSERT INTO users (id, email, password_hash, is_admin, created_at)"
            " VALUES ('2f6b1f0e-3c1d-4b6a-9d53-0a1b2c3d4e5f', 'a@example.com', 'x', true, now())"
        )
        connection.execute(
            "INSERT INTO sessions (id, user_id, token, csrf_token, created_at) VALUES"
            " (gen_random_uuid(), '2f6b1f0e-3c1d-4b6a-9d53-0a1b2c3d4e5f', 't', 'c', now() - interval '1 year')"
        )
    command.upgrade(config, "0017_people")
    with psycopg.connect(postgres_database) as connection:
        row = connection.execute("SELECT expires_at - now() FROM sessions").fetchone()
    assert row is not None and timedelta(days=6, hours=23) < row[0] <= timedelta(days=7)
    command.downgrade(config, "0016_first_run")
    reset_settings_cache()
