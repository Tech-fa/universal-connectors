from __future__ import annotations

import hashlib
import re
import secrets
import string
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.api_keys.models import ApiKey
from app.errors import ApiError

PREFIX_LENGTH = 8
SECRET_LENGTH = 32
MAX_NAME_LENGTH = 255
URLSAFE_ALPHABET = string.ascii_letters + string.digits + "-_"
ALLOWED_PERMISSIONS = {"read", "write", "manage"}
# Finds a key that ended up in other text by mistake. A whole key is found anywhere, a part of one
# only at the start of a word, so that "callback_42" or "stock_items" is left alone.
KEY_IN_TEXT = re.compile(
    rf"ck_[A-Za-z0-9_-]{{{PREFIX_LENGTH}}}_[A-Za-z0-9_-]{{{SECRET_LENGTH},}}"
    r"|(?<![A-Za-z0-9])ck_[A-Za-z0-9_-]+"
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_key(full_key: str) -> str:
    return hashlib.sha256(full_key.encode("utf-8")).hexdigest()


def _random_urlsafe(length: int) -> str:
    return "".join(secrets.choice(URLSAFE_ALPHABET) for _ in range(length))


def generate_key_material() -> tuple[str, str, str]:
    prefix = _random_urlsafe(PREFIX_LENGTH)
    secret = _random_urlsafe(SECRET_LENGTH)
    full_key = f"ck_{prefix}_{secret}"
    return full_key, prefix, hash_key(full_key)


def _reject_nul(value: str, field: str) -> None:
    # Postgres text and JSONB cannot store NUL.
    if "\x00" in value:
        raise ApiError("invalid_request", f"{field} contains an invalid character")


def normalize_scopes(scopes: Any) -> dict[str, Any]:
    if not isinstance(scopes, dict):
        raise ApiError("invalid_request", "scopes must be an object")
    integrations = scopes.get("integrations")
    permissions = scopes.get("permissions")
    if integrations == "all":
        normalized_integrations: str | list[str] = "all"
    elif isinstance(integrations, list) and integrations and all(
        isinstance(item, str) and item.strip() for item in integrations
    ):
        normalized_integrations = [item.strip() for item in integrations]
    elif isinstance(integrations, str) and integrations.strip() and integrations.strip() != "all":
        normalized_integrations = integrations.strip()
    else:
        raise ApiError("invalid_request", "integrations must be all, a list of ids, or a connector slug")
    _reject_nul("".join(normalized_integrations), "integrations")
    if not isinstance(permissions, list) or not permissions:
        raise ApiError("invalid_request", "permissions must include read, write, or manage")
    normalized_permissions: list[str] = []
    for permission in permissions:
        if not isinstance(permission, str) or permission not in ALLOWED_PERMISSIONS:
            raise ApiError("invalid_request", "permissions must be read, write, or manage")
        if permission not in normalized_permissions:
            normalized_permissions.append(permission)
    return {"integrations": normalized_integrations, "permissions": normalized_permissions}


def key_status(api_key: ApiKey, now: datetime | None = None) -> str:
    current = now or utcnow()
    if api_key.revoked_at is not None and api_key.revoked_at <= current:
        return "revoked"
    if api_key.grace_until is not None and api_key.grace_until <= current:
        return "revoked"
    if api_key.expires_at is not None and api_key.expires_at <= current:
        return "expired"
    return "active"


def serialize_key(api_key: ApiKey, *, full_key: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": str(api_key.id),
        "name": api_key.name,
        "prefix": api_key.prefix,
        "scopes": api_key.scopes,
        "created_at": api_key.created_at.isoformat(),
        "last_used_at": api_key.last_used_at.isoformat() if api_key.last_used_at else None,
        "expires_at": api_key.expires_at.isoformat() if api_key.expires_at else None,
        "status": key_status(api_key),
    }
    if full_key is not None:
        payload["key"] = full_key
    return payload


def _unique_material(session: Session) -> tuple[str, str, str]:
    for _ in range(8):
        full_key, prefix, key_hash = generate_key_material()
        existing = session.scalar(select(ApiKey.id).where(ApiKey.prefix == prefix))
        if existing is None:
            return full_key, prefix, key_hash
    raise RuntimeError("Could not allocate a unique key prefix")


def create_api_key(
    session: Session,
    *,
    user_id: uuid.UUID,
    name: str,
    scopes: Any,
    expires_at: datetime | None,
) -> tuple[ApiKey, str]:
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ApiError("invalid_request", "name is required")
    if len(cleaned_name) > MAX_NAME_LENGTH:
        raise ApiError("invalid_request", f"name must be at most {MAX_NAME_LENGTH} characters")
    _reject_nul(cleaned_name, "name")
    normalized = normalize_scopes(scopes)
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at is not None and expires_at <= utcnow():
        raise ApiError("invalid_request", "expires_at must be in the future")
    full_key, prefix, key_hash = _unique_material(session)
    api_key = ApiKey(
        user_id=user_id,
        name=cleaned_name,
        prefix=prefix,
        key_hash=key_hash,
        scopes=normalized,
        created_at=utcnow(),
        expires_at=expires_at,
    )
    session.add(api_key)
    session.flush()
    return api_key, full_key


def api_keys_query(user_id: uuid.UUID) -> Select[ApiKey]:
    return select(ApiKey).where(ApiKey.user_id == user_id)


def get_api_key(
    session: Session, user_id: uuid.UUID, key_id: uuid.UUID, *, for_update: bool = False
) -> ApiKey:
    api_key = session.get(ApiKey, key_id, with_for_update=for_update)
    if api_key is None or api_key.user_id != user_id:
        raise ApiError("api_key_not_found")
    return api_key


def revoke_api_key(session: Session, user_id: uuid.UUID, key_id: uuid.UUID) -> ApiKey:
    api_key = get_api_key(session, user_id, key_id, for_update=True)
    if key_status(api_key) != "revoked":
        api_key.revoked_at = utcnow()
        api_key.grace_until = None
        session.flush()
    return api_key


def rotate_api_key(
    session: Session,
    user_id: uuid.UUID,
    key_id: uuid.UUID,
    grace_days: int,
) -> tuple[ApiKey, ApiKey, str]:
    if not isinstance(grace_days, int) or isinstance(grace_days, bool):
        raise ApiError("invalid_request", "grace_days must be an integer from 0 to 7")
    if grace_days < 0 or grace_days > 7:
        raise ApiError("invalid_request", "grace_days must be between 0 and 7")
    old_key = get_api_key(session, user_id, key_id, for_update=True)
    status = key_status(old_key)
    if status != "active":
        # The new key copies the expiry, so rotating an expired key would create a dead one.
        raise ApiError(
            "invalid_request",
            f"Cannot rotate a key that is {status}",
            hint="Create a new API key instead.",
        )
    now = utcnow()
    if grace_days == 0:
        old_key.revoked_at = now
        old_key.grace_until = None
    else:
        # Rotating again may shorten a running grace period, never extend it.
        grace_until = now + timedelta(days=grace_days)
        old_key.grace_until = min(old_key.grace_until or grace_until, grace_until)
    new_key, full_key = create_api_key(
        session,
        user_id=user_id,
        name=old_key.name,
        scopes=old_key.scopes,
        expires_at=old_key.expires_at,
    )
    session.flush()
    return old_key, new_key, full_key
