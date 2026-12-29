"""Persist integration settings and run the connector connection test."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from jsonschema import Draft202012Validator
from sqlalchemy import select, update
from sqlalchemy.exc import DataError

from app.connectors.connection import run_connection_test
from app.connectors.registry import LoadedConnector, get_enabled
from app.db import get_session_factory
from app.errors import ApiError
from app.integrations.models import Integration, IntegrationStatusHistory
from app.integrations.status import apply_submit_status, set_status
from app.logging import set_integration_id
from app.vault import (
    IntegrationSecret,
    VaultError,
    decrypt_integration_settings,
    secret_field_names,
    store_form_secrets,
)

MAX_NAME_LENGTH = 255
LAST4_MIN_LENGTH = 12


def save_integration(
    connector_slug: str,
    settings: dict[str, Any],
    *,
    integration_id: uuid.UUID | None = None,
    name: str | None = None,
    draft: bool = False,
) -> tuple[Integration, dict[str, Any] | None]:
    """Save settings. A submit then runs the connector connection test."""

    connector = get_enabled(connector_slug)
    if connector is None:
        raise ApiError("connector_not_found")

    now = datetime.now(timezone.utc)
    session = get_session_factory()()
    try:
        if integration_id is None:
            to_store = dict(settings)
            validate_form_settings(connector, to_store, draft=draft)
            integration = Integration(
                id=uuid.uuid4(),
                connector_slug=connector_slug,
                name=_stored_name(name, connector.name),
                settings={},
                last_test=None,
                status="",
                created_at=now,
                updated_at=now,
            )
            session.add(integration)
            session.flush()
        else:
            existing = session.get(Integration, integration_id)
            if existing is None:
                raise ApiError("integration_not_found")
            if existing.connector_slug != connector_slug:
                raise ApiError(
                    "invalid_request",
                    "The connector of an integration cannot be changed.",
                    hint="Create a new integration for the other connector.",
                )
            if draft and existing.status != "draft":
                raise ApiError(
                    "conflict",
                    "Only a draft integration can be saved as a draft.",
                    hint="Submit the form, or keep saving while the integration is still a draft.",
                )
            integration = existing
            if name is not None:
                integration.name = _stored_name(name, integration.name)
            integration.updated_at = now
            to_store = merge_settings(integration, settings)
            validate_form_settings(connector, to_store, draft=draft)

        integration.settings = store_form_secrets(
            session,
            integration.id,
            connector_slug,
            to_store,
        )
        session.commit()
        session.refresh(integration)
        session.expunge(integration)
    except DataError as exc:
        # Postgres refuses some JSON values, such as a NUL character in a string.
        session.rollback()
        problem = {"field": "settings", "message": "Settings contain a value that cannot be stored"}
        raise ApiError("validation_failed", details=[problem]) from exc
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

    set_integration_id(str(integration.id))
    return _finish_save(integration, connector, draft=draft)


def update_integration(
    integration_id: uuid.UUID,
    *,
    name: str | None = None,
    settings: dict[str, Any] | None = None,
    connector_slug: str | None = None,
    draft: bool = False,
) -> tuple[Integration, dict[str, Any] | None]:
    """Change name and/or settings. Settings changes re-run the connection test."""

    session = get_session_factory()()
    try:
        integration = session.get(Integration, integration_id)
        if integration is None:
            raise ApiError("integration_not_found")
        slug = integration.connector_slug
        session.expunge(integration)
    finally:
        session.close()

    if connector_slug is not None and connector_slug != slug:
        raise ApiError(
            "invalid_request",
            "The connector of an integration cannot be changed.",
            hint="Create a new integration for the other connector.",
        )

    if settings is not None:
        saved, result = save_integration(
            slug,
            settings,
            integration_id=integration_id,
            name=name,
            draft=draft,
        )
        return saved, result

    if name is None:
        loaded = get_integration(integration_id)
        return loaded, loaded.last_test

    now = datetime.now(timezone.utc)
    with get_session_factory().begin() as session:
        stored = session.get(Integration, integration_id)
        if stored is None:
            raise ApiError("integration_not_found")
        stored.name = _stored_name(name, stored.name)
        stored.updated_at = now
        session.flush()
        session.refresh(stored)
        session.expunge(stored)
    set_integration_id(str(stored.id))
    return stored, stored.last_test


def get_integration(integration_id: uuid.UUID) -> Integration:
    with get_session_factory()() as session:
        integration = session.get(Integration, integration_id)
        if integration is None:
            raise ApiError("integration_not_found")
        session.expunge(integration)
        return integration


def _latest_fix_hint(integration_id: uuid.UUID) -> str | None:
    with get_session_factory()() as session:
        row = session.scalars(
            select(IntegrationStatusHistory)
            .where(IntegrationStatusHistory.integration_id == integration_id)
            .order_by(
                IntegrationStatusHistory.changed_at.desc(),
                IntegrationStatusHistory.id.desc(),
            )
            .limit(1)
        ).first()
        return None if row is None else row.fix_hint


def _error_hint(integration: Integration) -> str | None:
    last_test = integration.last_test if isinstance(integration.last_test, dict) else {}
    for item in last_test.get("warnings") or []:
        if not isinstance(item, dict):
            continue
        if item.get("message") != integration.last_error:
            continue
        hint = item.get("hint")
        if isinstance(hint, str) and hint.strip():
            return hint
    return _latest_fix_hint(integration.id)


def serialize_integration(
    integration: Integration,
    *,
    test: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Public integration body. Secret values are never included."""

    payload: dict[str, Any] = {
        "id": str(integration.id),
        "connector_slug": integration.connector_slug,
        "name": integration.name,
        "status": integration.status,
        "settings": public_settings(integration),
        "created_at": integration.created_at.isoformat(),
        "updated_at": integration.updated_at.isoformat(),
        "last_sync_at": integration.last_sync_at.isoformat() if integration.last_sync_at else None,
        "last_error": integration.last_error,
        "last_error_hint": _error_hint(integration) if integration.last_error else None,
        "last_test": integration.last_test if test is None else test,
    }
    if test is not None:
        payload["test"] = test
    return payload


def public_settings(integration: Integration) -> dict[str, Any]:
    public = dict(integration.settings or {})
    fields = secret_fields(integration.connector_slug)
    try:
        plain = decrypt_integration_settings(
            integration.id,
            integration.settings,
            integration.connector_slug,
        )
    except VaultError:
        stored = _stored_secret_names(integration.id)
        for name in fields:
            public[name] = {"set": name in stored}
        return public
    for name, field_type in fields.items():
        public[name] = secret_mask(plain.get(name), field_type)
    return public


def _stored_secret_names(integration_id: uuid.UUID) -> set[str]:
    with get_session_factory()() as session:
        rows = session.scalars(
            select(IntegrationSecret.name).where(IntegrationSecret.integration_id == integration_id)
        ).all()
        return set(rows)


def secret_mask(value: Any, field_type: str) -> dict[str, Any]:
    if value is None:
        return {"set": False}
    masked: dict[str, Any] = {"set": True}
    if field_type == "json-file":
        return masked
    if isinstance(value, str) and len(value) >= LAST4_MIN_LENGTH:
        masked["last4"] = value[-4:]
    return masked


def secret_fields(connector_slug: str) -> dict[str, str]:
    connector = get_enabled(connector_slug)
    if connector is None:
        return {name: "secret" for name in secret_field_names(connector_slug)}
    fields: dict[str, str] = {}
    properties = connector.form_schema.get("properties") or {}
    for field_name, field_schema in properties.items():
        hints = field_schema.get("x-ui") or {}
        if hints.get("secret") is True or hints.get("type") == "secret":
            fields[field_name] = str(hints.get("type") or "secret")
    return fields


def merge_settings(integration: Integration, incoming: dict[str, Any]) -> dict[str, Any]:
    """Keep omitted, empty, or masked secrets; a new value replaces; null clears."""

    current = decrypt_integration_settings(
        integration.id,
        integration.settings,
        integration.connector_slug,
    )
    merged = dict(current)
    names = secret_field_names(integration.connector_slug)
    for key, value in incoming.items():
        if key not in names:
            merged[key] = value
            continue
        if value is None:
            merged.pop(key, None)
        elif value == "" or _is_secret_mask(value):
            continue
        else:
            merged[key] = value
    return merged


def _is_secret_mask(value: Any) -> bool:
    """True when the caller sent back the public {set, last4} object."""

    if not isinstance(value, dict) or "set" not in value:
        return False
    if set(value) - {"set", "last4"}:
        return False
    if not isinstance(value["set"], bool):
        return False
    if "last4" in value and not isinstance(value["last4"], str):
        return False
    return True


def test_saved_integration(integration_id: uuid.UUID) -> dict[str, Any]:
    """Run the connection test for a saved integration."""

    with get_session_factory()() as session:
        integration = session.get(Integration, integration_id)
        if integration is None:
            raise ApiError("integration_not_found")
        session.expunge(integration)
    set_integration_id(str(integration.id))
    if integration.status in {"draft", "connecting"}:
        raise ApiError("integration_not_ready")
    result = _test_and_store(integration)
    current = get_integration(integration.id)
    if current.status not in {"paused", "disconnected"}:
        apply_submit_status(current.id, test_result=result, connecting=False)
    return result


def _test_and_store(integration: Integration) -> dict[str, Any]:
    """Test a detached integration and store the result.

    No database connection is held while the provider is called. ``updated_at`` marks the
    settings save, so a result for settings replaced in the meantime is not stored.
    """

    plain_settings = decrypt_integration_settings(
        integration.id,
        integration.settings,
        integration.connector_slug,
    )
    from app.kit.context import set_vault_integration

    set_vault_integration(integration.id)
    try:
        result = run_connection_test(integration.connector_slug, plain_settings)
    finally:
        set_vault_integration(None)
    with get_session_factory().begin() as session:
        session.execute(
            update(Integration)
            .where(Integration.id == integration.id, Integration.updated_at == integration.updated_at)
            .values(last_test=result)
        )
    return result


def _finish_save(
    integration: Integration,
    connector: LoadedConnector,
    *,
    draft: bool,
) -> tuple[Integration, dict[str, Any] | None]:
    if draft:
        saved = set_status(
            integration.id,
            "draft",
            reason="Saved as a draft.",
            fix_hint="Fill in the required fields and submit the form.",
        )
        saved.last_test = integration.last_test
        return saved, None

    connecting = connector.oauth and not _has_oauth_token(integration.id)
    if connecting:
        saved = apply_submit_status(integration.id, test_result=None, connecting=True)
        saved.last_test = integration.last_test
        return saved, None

    result = _test_and_store(integration)
    current = get_integration(integration.id)
    if current.status in {"paused", "disconnected"}:
        current.last_test = result
        return current, result
    saved = apply_submit_status(current.id, test_result=result, connecting=False)
    saved.last_test = result
    return saved, result


def validate_form_settings(
    connector: LoadedConnector,
    settings: dict[str, Any],
    *,
    draft: bool,
) -> None:
    """Check settings against the connector form. Drafts may omit required fields."""

    schema = dict(connector.form_schema)
    properties = schema.get("properties") or {}
    required = list(schema.get("required") or [])
    problems: list[dict[str, str]] = []
    present: dict[str, Any] = {}

    for name in required:
        if _is_empty(settings.get(name)):
            if not draft:
                problems.append({"field": name, "message": "This field is required."})

    for name, value in settings.items():
        if name not in properties or _is_empty(value):
            continue
        present[name] = value

    check_schema = dict(schema)
    check_schema["required"] = []
    validator = Draft202012Validator(check_schema)
    for error in validator.iter_errors(present):
        field = str(error.path[0]) if error.path else "settings"
        problems.append({"field": field, "message": error.message})

    for name, value in present.items():
        field_schema = properties.get(name) or {}
        hints = field_schema.get("x-ui") or {}
        options = hints.get("options")
        field_type = hints.get("type")
        if field_type == "select" and isinstance(options, list) and value not in options:
            problems.append({"field": name, "message": "Choose one of the listed options."})
        if field_type == "multi-select" and isinstance(options, list) and isinstance(value, list):
            if any(item not in options for item in value):
                problems.append({"field": name, "message": "Choose only the listed options."})

    unique: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for problem in problems:
        key = (problem["field"], problem["message"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(problem)
    if unique:
        raise ApiError("validation_failed", details=unique)


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def _has_oauth_token(integration_id: uuid.UUID) -> bool:
    with get_session_factory()() as session:
        row = session.get(IntegrationSecret, (integration_id, "oauth_access_token"))
        return row is not None


def _stored_name(name: str | None, fallback: str) -> str:
    if name is None:
        chosen = fallback
    else:
        chosen = name.strip()
        if not chosen:
            raise ApiError("invalid_request", "The integration name is empty.", hint="Send a name.")
        if "\x00" in chosen:
            problem = {"field": "name", "message": "Name contains a value that cannot be stored"}
            raise ApiError("validation_failed", details=[problem])
    if len(chosen) > MAX_NAME_LENGTH:
        raise ApiError(
            "invalid_request",
            f"The integration name is longer than {MAX_NAME_LENGTH} characters.",
            hint=f"Send a name of {MAX_NAME_LENGTH} characters or fewer.",
        )
    return chosen
