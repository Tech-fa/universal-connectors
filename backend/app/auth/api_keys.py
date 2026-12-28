"""Authenticate a request by the API key in its headers."""

from __future__ import annotations

import hmac
import re

from sqlalchemy import select
from starlette.requests import Request

from app.api_keys.models import ApiKey
from app.api_keys.service import PREFIX_LENGTH, hash_key, key_status, utcnow
from app.auth.errors import ApiAuthError, invalid_api_key
from app.db import get_session_factory

API_KEY_HEADER = "X-API-Key"

# The prefix may itself contain "_", so it is read by length and not by splitting.
_KEY_PATTERN = re.compile(rf"ck_([A-Za-z0-9_-]{{{PREFIX_LENGTH}}})_[A-Za-z0-9_-]+")
_NO_HASH = "0" * 64


def presented_key(request: Request) -> str | None:
    """Return the key the caller sent, or None when no key header is present.

    ``Authorization: Bearer`` wins over ``X-API-Key``. Another Authorization scheme is not a key.
    """

    scheme, _, credentials = request.headers.get("Authorization", "").strip().partition(" ")
    if scheme.lower() == "bearer":
        return credentials.strip()
    header = request.headers.get(API_KEY_HEADER)
    return header.strip() if header is not None else None


def authenticate_api_key(full_key: str) -> ApiKey:
    """Return the detached key row and record its use, or raise a 401 ``ApiAuthError``."""

    match = _KEY_PATTERN.fullmatch(full_key)
    if match is None:
        raise invalid_api_key()

    with get_session_factory()() as db:
        api_key = db.scalar(select(ApiKey).where(ApiKey.prefix == match.group(1)))
        stored_hash = api_key.key_hash if api_key is not None else _NO_HASH
        # The hash comes first: only a holder of the full key may learn that it expired.
        if not hmac.compare_digest(hash_key(full_key), stored_hash) or api_key is None:
            raise invalid_api_key()

        now = utcnow()
        status = key_status(api_key, now)
        if status == "revoked":
            raise ApiAuthError(
                401, "revoked_api_key", "The API key was revoked.", api_key_id=api_key.id
            )
        if status == "expired":
            raise ApiAuthError(
                401, "expired_api_key", "The API key has expired.", api_key_id=api_key.id
            )

        api_key.last_used_at = now
        db.commit()
        db.expunge(api_key)
        return api_key
