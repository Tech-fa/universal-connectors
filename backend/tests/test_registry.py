from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field
from pydantic.config import JsonDict

from conftest import TEST_MASTER_KEY, admin_environ, reset_database, sign_in

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from app.connectors.registry import (  # noqa: E402
    disabled_connectors,
    enabled_connectors,
    get_enabled,
    load_registry,
)

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def test_loads_declaration() -> None:
    load_registry(["fakes.connectors.demo"])

    loaded = get_enabled("demo")
    assert loaded is not None
    assert loaded.slug == "demo"
    assert loaded.name == "Demo"
    assert loaded.description
    assert loaded.icon
    assert isinstance(loaded.form, type) and issubclass(loaded.form, BaseModel)
    assert loaded.form_schema
    assert loaded.resource_types
    assert isinstance(loaded.router, APIRouter)
    assert loaded.jobs
    assert callable(loaded.connection_test)


def test_broken_connector_disabled(postgres_database: str) -> None:
    reset_database(postgres_database)
    env = admin_environ()
    env["DATABASE_URL"] = postgres_database
    previous = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    os.environ["MASTER_KEYS"] = TEST_MASTER_KEY

    from app.connectors import registry
    from app.main import app
    from app.settings import reset_settings_cache

    reset_settings_cache()
    original = list(registry.CONNECTORS)
    registry.CONNECTORS[:] = ["fakes.connectors.demo", "fakes.connectors.broken"]
    try:
        with TestClient(app) as client:
            sign_in(client)
            listing = client.get("/api/connectors")
            assert listing.status_code == 200
            payload = listing.json()
            connectors = payload["items"]
            enabled_slugs = {item["slug"] for item in connectors}
            assert "demo" in enabled_slugs
            assert "broken" not in enabled_slugs

            health = client.get("/api/health")
            assert health.status_code == 200

        enabled_slugs = {connector.slug for connector in enabled_connectors()}
        assert "demo" in enabled_slugs
        assert "broken" not in enabled_slugs
        assert get_enabled("broken") is None

        disabled = {item.slug: item for item in disabled_connectors()}
        broken = disabled.get("broken") or disabled.get("fakes.connectors.broken")
        assert broken is not None
        assert broken.problems
    finally:
        registry.CONNECTORS[:] = original
        registry.load_registry()
        reset_settings_cache()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.mark.parametrize("attribute", ["jobs", "resource_types"])
def test_malformed_declaration_value_is_disabled(
    monkeypatch: pytest.MonkeyPatch, attribute: str
) -> None:
    from fakes.connectors import extra

    monkeypatch.setattr(extra, attribute, 5)
    registry = load_registry(["fakes.connectors.extra", "fakes.connectors.demo"])

    assert list(registry.enabled) == ["demo"]
    assert [item.slug for item in registry.disabled] == ["extra"]
    assert registry.disabled[0].problems


def test_invalid_json_schema_is_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from fakes.connectors import extra

    from app.connectors.base import ResourceType

    monkeypatch.setattr(
        extra,
        "resource_types",
        [ResourceType(name="row", schema={"type": "not-a-real-type"})],
    )
    registry = load_registry(["fakes.connectors.extra", "fakes.connectors.demo"])

    assert list(registry.enabled) == ["demo"]
    assert [item.slug for item in registry.disabled] == ["extra"]
    assert registry.disabled[0].problems


def test_invalid_resource_name_is_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from fakes.connectors import extra

    from app.connectors.base import ResourceType

    monkeypatch.setattr(
        extra,
        "resource_types",
        [
            ResourceType(
                name="bad name",
                schema={"type": "object", "properties": {"id": {"type": "string"}}},
            )
        ],
    )
    registry = load_registry(["fakes.connectors.extra", "fakes.connectors.demo"])

    assert list(registry.enabled) == ["demo"]
    assert [item.slug for item in registry.disabled] == ["extra"]
    assert registry.disabled[0].problems


@pytest.mark.parametrize("slug", ["dEmo", "d\u00e9mo", "demo-", "de--mo", "demo\n", "1demo"])
def test_slug_that_is_not_url_safe_is_disabled(monkeypatch: pytest.MonkeyPatch, slug: str) -> None:
    from fakes.connectors import extra

    monkeypatch.setattr(extra, "slug", slug)
    registry = load_registry(["fakes.connectors.extra", "fakes.connectors.demo"])

    assert list(registry.enabled) == ["demo"]
    assert registry.disabled[0].problems == ["slug is invalid"]


@pytest.mark.parametrize(
    ("hints", "problem"),
    [
        ({"type": "text"}, "form field account is missing a label"),
        (
            {"type": "text", "label": "Account", "step": "nowhere"},
            "form field account uses an unknown step",
        ),
    ],
)
def test_form_field_with_broken_hints_is_disabled(
    monkeypatch: pytest.MonkeyPatch, hints: JsonDict, problem: str
) -> None:
    from fakes.connectors import extra

    class BrokenHintsForm(BaseModel):
        account: str = Field(json_schema_extra={"x-ui": hints})

    monkeypatch.setattr(extra, "form", BrokenHintsForm)
    registry = load_registry(["fakes.connectors.extra", "fakes.connectors.demo"])

    assert list(registry.enabled) == ["demo"]
    assert registry.disabled[0].problems == [problem]


def test_duplicate_slug_keeps_the_first_connector(monkeypatch: pytest.MonkeyPatch) -> None:
    from fakes.connectors import extra

    monkeypatch.setattr(extra, "slug", "demo")
    registry = load_registry(["fakes.connectors.demo", "fakes.connectors.extra"])

    assert registry.enabled["demo"].module == "fakes.connectors.demo"
    assert registry.disabled[0].module == "fakes.connectors.extra"
    assert registry.disabled[0].problems == ["duplicate slug demo"]


def test_adding_connector_needs_one_line() -> None:
    load_registry(["fakes.connectors.demo"])
    assert get_enabled("extra") is None

    load_registry(["fakes.connectors.demo", "fakes.connectors.extra"])
    extra = get_enabled("extra")
    assert extra is not None
    assert extra.slug == "extra"
    assert extra.name == "Extra"

    slugs = ("demo", "extra", "gmail", "google-calendar", "google_calendar", "quickbooks", "broken")
    for path in APP_DIR.rglob("*.py"):
        relative = path.relative_to(APP_DIR)
        if relative.parts and relative.parts[0] == "connectors" and len(relative.parts) > 2:
            continue
        if relative.as_posix() == "connectors/registry.py":
            continue
        text = path.read_text(encoding="utf-8").lower()
        for slug in slugs:
            hard_coded = (
                f'"{slug}"' in text
                or f"'{slug}'" in text
                or f"connectors.{slug}" in text
                or f"connectors/{slug}" in text
            )
            assert not hard_coded, f"{relative} hard-codes connector slug {slug!r}"
