"""Envelope encryption for integration secrets, OAuth tokens and secrets of the install."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import ForeignKey, LargeBinary, String, Uuid, delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.db import Base, get_session_factory
from app.logging import remember_secret
from app.settings import get_settings

logger = logging.getLogger(__name__)

NONCE_SIZE = 12
DATA_KEY_SIZE = 32
FINGERPRINT_LENGTH = 16


class VaultError(Exception):
    """Raised when a secret cannot be encrypted or decrypted."""


class IntegrationDataKey(Base):
    __tablename__ = "integration_data_keys"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("integrations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    master_key_fingerprint: Mapped[str] = mapped_column(String(32), nullable=False)


class IntegrationSecret(Base):
    __tablename__ = "integration_secrets"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("integrations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class InstallSecret(Base):
    """A secret of the whole install, such as a webhook address, with its own data key."""

    __tablename__ = "install_secrets"

    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    master_key_fingerprint: Mapped[str] = mapped_column(String(32), nullable=False)


def master_key_fingerprint(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:FINGERPRINT_LENGTH]


def secret_field_names(connector_slug: str) -> set[str]:
    from app.connectors.registry import get_enabled, load_registry

    connector = get_enabled(connector_slug)
    if connector is None:
        load_registry()
        connector = get_enabled(connector_slug)
    if connector is None:
        return set()
    names: set[str] = set()
    properties = connector.form_schema.get("properties") or {}
    for field_name, field_schema in properties.items():
        hints = field_schema.get("x-ui") or {}
        if hints.get("secret") is True or hints.get("type") == "secret":
            names.add(field_name)
    return names


def split_secret_settings(
    connector_slug: str,
    settings: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    names = secret_field_names(connector_slug)
    public = {key: value for key, value in settings.items() if key not in names}
    secrets = {
        key: settings[key]
        for key in names
        if key in settings and settings[key] is not None
    }
    return public, secrets


def store_form_secrets(
    session: Session,
    integration_id: uuid.UUID,
    connector_slug: str,
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Encrypt secret form fields and return the settings JSON to persist."""

    public, secrets = split_secret_settings(connector_slug, settings)
    names = secret_field_names(connector_slug)
    for name in sorted(names):
        if name in secrets:
            _store_secret(session, integration_id, name, secrets[name])
        else:
            session.execute(
                delete(IntegrationSecret).where(
                    IntegrationSecret.integration_id == integration_id,
                    IntegrationSecret.name == name,
                )
            )
    return public


def decrypt_integration_settings(
    integration_id: uuid.UUID,
    stored: dict[str, Any] | None,
    connector_slug: str | None = None,
) -> dict[str, Any]:
    """Return stored settings with secret form fields decrypted into memory.

    Other vault values, such as OAuth tokens, are not form fields and are left out.
    """

    merged = dict(stored or {})
    if connector_slug is None:
        connector_slug = _connector_slug(integration_id)
    names = secret_field_names(connector_slug) if connector_slug else set()
    session = get_session_factory()()
    try:
        rows = session.scalars(
            select(IntegrationSecret).where(IntegrationSecret.integration_id == integration_id)
        ).all()
        for row in rows:
            if row.name not in names:
                continue
            merged[row.name] = _decrypt_row(session, row)
    finally:
        session.close()
    return merged


def encrypt_secret(integration_id: uuid.UUID, name: str, value: Any) -> None:
    session = get_session_factory()()
    try:
        _store_secret(session, integration_id, name, value)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def decrypt_secret(integration_id: uuid.UUID, name: str) -> Any:
    session = get_session_factory()()
    try:
        return read_secret(session, integration_id, name)
    finally:
        session.close()


def delete_secret(integration_id: uuid.UUID, name: str) -> None:
    session = get_session_factory()()
    try:
        session.execute(
            delete(IntegrationSecret).where(
                IntegrationSecret.integration_id == integration_id,
                IntegrationSecret.name == name,
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def store_secrets(session: Session, integration_id: uuid.UUID, values: Mapping[str, Any]) -> None:
    """Encrypt secrets of one integration in the transaction of the caller."""

    for name, value in values.items():
        _store_secret(session, integration_id, name, value)


def read_secret(session: Session, integration_id: uuid.UUID, name: str) -> Any:
    row = session.get(IntegrationSecret, (integration_id, name))
    if row is None:
        raise VaultError(f"Secret {name} is not stored for this integration")
    return _decrypt_row(session, row)


def delete_secrets(session: Session, integration_id: uuid.UUID, names: Iterable[str]) -> None:
    session.execute(
        delete(IntegrationSecret).where(
            IntegrationSecret.integration_id == integration_id, IntegrationSecret.name.in_(list(names))
        )
    )


def store_install_secret(session: Session, name: str, value: Any) -> None:
    data_key = AESGCM.generate_key(bit_length=256)
    active = get_settings().MASTER_KEYS[0]
    values = {
        "ciphertext": _seal(data_key, _encode_secret(value), _install_aad(name)),
        "wrapped_key": _seal(active, data_key, _install_aad(name)),
        "master_key_fingerprint": master_key_fingerprint(active),
    }
    session.execute(
        insert(InstallSecret)
        .values(name=name, **values)
        .on_conflict_do_update(index_elements=[InstallSecret.name], set_=values)
    )


def read_install_secret(session: Session, name: str) -> Any:
    """Return the secret, or None when it is not stored."""

    row = session.get(InstallSecret, name)
    if row is None:
        return None
    try:
        value = _decode_secret(_open(_install_data_key(row), row.ciphertext, _install_aad(name)))
    except (InvalidTag, ValueError) as exc:
        raise VaultError(f"Secret {name} could not be decrypted") from exc
    remember_secret(value)
    return value


def delete_install_secret(session: Session, name: str) -> None:
    session.execute(delete(InstallSecret).where(InstallSecret.name == name))


def _install_data_key(row: InstallSecret) -> bytes:
    master_key = _master_key_for_fingerprint(row.master_key_fingerprint)
    try:
        return _open(master_key, row.wrapped_key, _install_aad(row.name))
    except (InvalidTag, ValueError) as exc:
        raise VaultError(f"Secret {row.name} could not be decrypted") from exc


def _install_aad(name: str) -> bytes:
    # An integration id is 16 bytes, so the prefix keeps the two kinds apart.
    return f"install-secret:{name}".encode()


def _rotate_install_secrets(active: bytes) -> int:
    fingerprint = master_key_fingerprint(active)
    with get_session_factory().begin() as session:
        rows = session.scalars(
            select(InstallSecret).where(InstallSecret.master_key_fingerprint != fingerprint).with_for_update()
        ).all()
        for row in rows:
            row.wrapped_key = _seal(active, _install_data_key(row), _install_aad(row.name))
            row.master_key_fingerprint = fingerprint
        return len(rows)


def rotate_keys() -> int:
    """Re-wrap every data key with the first MASTER_KEYS value. Safe to rerun."""

    settings = get_settings()
    active = settings.MASTER_KEYS[0]
    active_fingerprint = master_key_fingerprint(active)
    rotated = 0
    session_factory = get_session_factory()
    with session_factory() as session:
        rows = session.scalars(select(IntegrationDataKey)).all()
        pending = [
            (row.integration_id, row.wrapped_key, row.master_key_fingerprint) for row in rows
        ]
    for integration_id, wrapped_key, fingerprint in pending:
        if fingerprint == active_fingerprint:
            continue
        data_key = _unwrap_data_key(integration_id, wrapped_key, fingerprint)
        new_wrapped = _wrap_data_key(integration_id, data_key, active)
        with session_factory.begin() as session:
            current = session.get(IntegrationDataKey, integration_id)
            if current is None:
                continue
            if current.master_key_fingerprint == active_fingerprint:
                continue
            current.wrapped_key = new_wrapped
            current.master_key_fingerprint = active_fingerprint
        rotated += 1
    return rotated + _rotate_install_secrets(active)


def encrypt_existing_plaintext(connection: Connection) -> None:
    """Move plaintext secret form fields out of integrations.settings."""

    from app.connectors.registry import get_enabled, load_registry

    load_registry()
    rows = connection.execute(
        text("SELECT id, connector_slug, settings FROM integrations")
    ).mappings()
    for row in rows:
        integration_id = row["id"]
        if not isinstance(integration_id, uuid.UUID):
            integration_id = uuid.UUID(str(integration_id))
        settings = dict(row["settings"] or {})
        if get_enabled(row["connector_slug"]) is None:
            logger.warning(
                "Settings of integration %s were not encrypted: connector %s is not enabled",
                integration_id,
                row["connector_slug"],
            )
            continue
        names = secret_field_names(row["connector_slug"])
        secrets = {
            name: settings.pop(name)
            for name in list(settings)
            if name in names and settings[name] is not None
        }
        if not secrets:
            continue
        data_key = _data_key_for_connection(connection, integration_id)
        for name, value in secrets.items():
            blob = _seal(data_key, _encode_secret(value), _aad(integration_id))
            connection.execute(
                text(
                    """
                    INSERT INTO integration_secrets (integration_id, name, ciphertext)
                    VALUES (:integration_id, :name, :ciphertext)
                    ON CONFLICT (integration_id, name)
                    DO UPDATE SET ciphertext = EXCLUDED.ciphertext
                    """
                ),
                {
                    "integration_id": integration_id,
                    "name": name,
                    "ciphertext": blob,
                },
            )
        connection.execute(
            text("UPDATE integrations SET settings = CAST(:settings AS jsonb) WHERE id = :id"),
            {"settings": json.dumps(settings), "id": integration_id},
        )


def restore_plaintext_secrets(connection: Connection) -> None:
    """Put decrypted secret fields back into integrations.settings for downgrade."""

    rows = connection.execute(
        text("SELECT id, connector_slug, settings FROM integrations")
    ).mappings()
    session = Session(bind=connection)
    try:
        for row in rows:
            integration_id = row["id"]
            if not isinstance(integration_id, uuid.UUID):
                integration_id = uuid.UUID(str(integration_id))
            settings = dict(row["settings"] or {})
            secret_rows = session.scalars(
                select(IntegrationSecret).where(
                    IntegrationSecret.integration_id == integration_id
                )
            ).all()
            if not secret_rows:
                continue
            for secret in secret_rows:
                settings[secret.name] = _decrypt_row(session, secret)
            connection.execute(
                text("UPDATE integrations SET settings = CAST(:settings AS jsonb) WHERE id = :id"),
                {"settings": json.dumps(settings), "id": integration_id},
            )
    finally:
        session.close()


def _store_secret(session: Session, integration_id: uuid.UUID, name: str, value: Any) -> None:
    data_key = _data_key_for_session(session, integration_id)
    blob = _seal(data_key, _encode_secret(value), _aad(integration_id))
    session.execute(
        insert(IntegrationSecret)
        .values(integration_id=integration_id, name=name, ciphertext=blob)
        .on_conflict_do_update(
            index_elements=[IntegrationSecret.integration_id, IntegrationSecret.name],
            set_={"ciphertext": blob},
        )
    )


def _decrypt_row(session: Session, row: IntegrationSecret) -> Any:
    data_key = _load_data_key(session, row.integration_id)
    try:
        plain = _open(data_key, row.ciphertext, _aad(row.integration_id))
    except (InvalidTag, ValueError) as exc:
        raise VaultError("Secret could not be decrypted for this integration") from exc
    value = _decode_secret(plain)
    remember_secret(value)
    return value


def _data_key_for_session(session: Session, integration_id: uuid.UUID) -> bytes:
    row = session.get(IntegrationDataKey, integration_id)
    if row is not None:
        return _unwrap_data_key(integration_id, row.wrapped_key, row.master_key_fingerprint)
    data_key = AESGCM.generate_key(bit_length=256)
    active = get_settings().MASTER_KEYS[0]
    session.execute(
        insert(IntegrationDataKey)
        .values(
            integration_id=integration_id,
            wrapped_key=_wrap_data_key(integration_id, data_key, active),
            master_key_fingerprint=master_key_fingerprint(active),
        )
        .on_conflict_do_nothing()
    )
    # Another writer may have stored the first data key; the stored one is the one to use.
    return _load_data_key(session, integration_id)


def _data_key_for_connection(connection: Connection, integration_id: uuid.UUID) -> bytes:
    row = connection.execute(
        text(
            """
            SELECT wrapped_key, master_key_fingerprint
            FROM integration_data_keys
            WHERE integration_id = :integration_id
            """
        ),
        {"integration_id": integration_id},
    ).mappings().first()
    if row is not None:
        wrapped = row["wrapped_key"]
        if isinstance(wrapped, memoryview):
            wrapped = wrapped.tobytes()
        return _unwrap_data_key(integration_id, wrapped, row["master_key_fingerprint"])
    data_key = AESGCM.generate_key(bit_length=256)
    active = get_settings().MASTER_KEYS[0]
    connection.execute(
        text(
            """
            INSERT INTO integration_data_keys (
                integration_id, wrapped_key, master_key_fingerprint
            )
            VALUES (:integration_id, :wrapped_key, :fingerprint)
            """
        ),
        {
            "integration_id": integration_id,
            "wrapped_key": _wrap_data_key(integration_id, data_key, active),
            "fingerprint": master_key_fingerprint(active),
        },
    )
    return data_key


def _load_data_key(session: Session, integration_id: uuid.UUID) -> bytes:
    row = session.get(IntegrationDataKey, integration_id)
    if row is None:
        raise VaultError("This integration has no data key")
    return _unwrap_data_key(integration_id, row.wrapped_key, row.master_key_fingerprint)


def _wrap_data_key(integration_id: uuid.UUID, data_key: bytes, master_key: bytes) -> bytes:
    return _seal(master_key, data_key, _aad(integration_id))


def _unwrap_data_key(integration_id: uuid.UUID, wrapped_key: bytes, fingerprint: str) -> bytes:
    master_key = _master_key_for_fingerprint(fingerprint)
    try:
        data_key = _open(master_key, wrapped_key, _aad(integration_id))
    except (InvalidTag, ValueError) as exc:
        raise VaultError("Data key could not be decrypted for this integration") from exc
    if len(data_key) != DATA_KEY_SIZE:
        raise VaultError("Data key could not be decrypted for this integration")
    return data_key


def _master_key_for_fingerprint(fingerprint: str) -> bytes:
    for key in get_settings().MASTER_KEYS:
        if master_key_fingerprint(key) == fingerprint:
            return key
    raise VaultError(f"Master key fingerprint {fingerprint} is not in MASTER_KEYS")


def _aad(integration_id: uuid.UUID) -> bytes:
    return integration_id.bytes


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < NONCE_SIZE + 16:
        raise VaultError("Secret could not be decrypted for this integration")
    nonce, payload = blob[:NONCE_SIZE], blob[NONCE_SIZE:]
    return AESGCM(key).decrypt(nonce, payload, aad)


def _encode_secret(value: Any) -> bytes:
    """Encode as JSON so numbers, booleans, and objects keep their type."""

    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def _decode_secret(plain: bytes) -> Any:
    return json.loads(plain)


def _connector_slug(integration_id: uuid.UUID) -> str | None:
    from app.integrations.models import Integration

    session = get_session_factory()()
    try:
        integration = session.get(Integration, integration_id)
        if integration is None:
            return None
        return integration.connector_slug
    finally:
        session.close()
