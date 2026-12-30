"""Invites, and removing a person.

Every change here first locks the users table (``lock_people``), so two changes cannot cross: two
admins removing each other, or an invite used while the person who made it is removed.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.api_keys.models import ApiKey
from app.auth.errors import invalid_api_key
from app.auth.models import User
from app.auth.service import create_admin, find_user_by_email, lock_people, normalize_email, user_count, utcnow
from app.errors import ApiError
from app.logging import remember_secret
from app.people.models import Invite
from app.settings import get_settings

INVITE_LIFETIME = timedelta(days=7)
MAX_EMAIL_LENGTH = 320
EMAIL = re.compile(r"[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invite_link(token: str) -> str:
    """The token is behind ``#``: a browser never sends that part, so no log or proxy sees it."""

    return f"{get_settings().PUBLIC_URL.rstrip('/')}/invite#{token}"


def _lock_people_as(session: Session, user_id: uuid.UUID) -> None:
    """Lock, then check that the caller was not removed while this call waited."""

    lock_people(session)
    if session.get(User, user_id) is None:
        raise invalid_api_key()


def create_invite(session: Session, *, invited_by: uuid.UUID, email: str) -> tuple[Invite, str]:
    """Return the invite and its token. An older invite for the same email stops working."""

    address = normalize_email(email)
    if len(address) > MAX_EMAIL_LENGTH or EMAIL.fullmatch(address) is None:
        raise ApiError("invalid_request", "email is not a valid email address.")
    _lock_people_as(session, invited_by)
    if find_user_by_email(session, address) is not None:
        raise ApiError(
            "conflict", "A person with this email already has an account.", hint="Ask them to sign in instead."
        )
    session.execute(delete(Invite).where(Invite.email == address))
    token = secrets.token_urlsafe(32)
    remember_secret(token)
    now = utcnow()
    invite = Invite(
        email=address,
        token_hash=_hash_token(token),
        invited_by=invited_by,
        created_at=now,
        expires_at=now + INVITE_LIFETIME,
    )
    session.add(invite)
    session.flush()
    return invite, token


def find_invite(session: Session, token: str) -> Invite:
    """Return the invite of a link that still works. Used, expired, changed and cancelled look the same."""

    remember_secret(token)
    invite = session.scalar(select(Invite).where(Invite.token_hash == _hash_token(token)))
    if invite is None or invite.expires_at <= utcnow():
        raise ApiError("invalid_invite")
    return invite


def accept_invite(session: Session, token: str, password: str) -> User:
    lock_people(session)
    invite = find_invite(session, token)
    user = create_admin(session, invite.email, password)
    session.delete(invite)
    session.flush()
    return user


def cancel_invite(session: Session, invite_id: uuid.UUID) -> None:
    lock_people(session)
    invite = session.get(Invite, invite_id)
    if invite is None:
        raise ApiError(
            "not_found",
            "Invite not found. It was used, cancelled or replaced.",
            hint="Get the open invites from GET /api/people/invites.",
        )
    session.delete(invite)
    session.flush()


def active_key_counts(session: Session, now: datetime) -> dict[uuid.UUID, int]:
    """How many keys that still work each person has. The same rule as ``key_status``."""

    rows = session.execute(
        select(ApiKey.user_id, func.count())
        .where(
            or_(ApiKey.revoked_at.is_(None), ApiKey.revoked_at > now),
            or_(ApiKey.grace_until.is_(None), ApiKey.grace_until > now),
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now),
        )
        .group_by(ApiKey.user_id)
    )
    return {user_id: count for user_id, count in rows}


def remove_person(session: Session, *, removed_by: uuid.UUID, user_id: uuid.UUID) -> int:
    """Delete the account and return how many working API keys stopped.

    The database deletes the sessions, API keys, open invites and started connections of the person
    with the account.
    """

    _lock_people_as(session, removed_by)
    user = session.get(User, user_id)
    if user is None:
        raise ApiError("person_not_found")
    if user_count(session) <= 1:
        raise ApiError("last_admin")
    stopped = active_key_counts(session, utcnow()).get(user_id, 0)
    session.execute(delete(User).where(User.id == user_id))
    return stopped
