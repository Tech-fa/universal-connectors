from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from app.auth.errors import invalid_api_key
from app.auth.models import AuthSession, User
from app.auth.passwords import hash_password, verify_password
from app.db import get_session_factory
from app.logging import remember_secret
from app.settings import Settings, load_settings

SESSION_COOKIE = "uc_session"
CSRF_HEADER = "X-CSRF-Token"
# Counted from the sign-in. Using the app does not make a session longer.
SESSION_LIFETIME = timedelta(days=7)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def client_ip(request: Request) -> str:
    if request.client is None or not request.client.host:
        return "unknown"
    return request.client.host


def cookie_secure(settings: Settings | None = None) -> bool:
    public_url = (settings or load_settings()).PUBLIC_URL
    return urlparse(public_url).scheme.lower() == "https"


def set_session_cookie(response: Response, token: str, settings: Settings | None = None) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=cookie_secure(settings),
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response, settings: Settings | None = None) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/",
        httponly=True,
        secure=cookie_secure(settings),
        samesite="lax",
    )


def user_count(session: Session) -> int:
    return int(session.scalar(select(func.count()).select_from(User)) or 0)


def lock_people(session: Session) -> None:
    """Let one change to the people run at a time.

    A table lock also covers the first admin, when there is no row to lock yet, and counting the last one.
    """

    session.execute(text("LOCK TABLE users IN EXCLUSIVE MODE"))


def hold_user(session: Session, user_id: uuid.UUID) -> None:
    """Keep the person from being removed until this transaction ends, or raise 401 when they are gone.

    Call it before anything else that writes a row of this person. Later it could deadlock with the removal.
    """

    if session.get(User, user_id, with_for_update={"read": True, "key_share": True}) is None:
        raise invalid_api_key()


def setup_required() -> bool:
    db = get_session_factory()()
    try:
        return user_count(db) == 0
    finally:
        db.close()


def find_user_by_email(session: Session, email: str) -> User | None:
    return session.scalar(select(User).where(User.email == email))


def create_admin(session: Session, email: str, password: str) -> User:
    user = User(
        email=normalize_email(email),
        password_hash=hash_password(password),
        is_admin=True,
        created_at=utcnow(),
    )
    session.add(user)
    session.flush()
    return user


def bootstrap_admin(settings: Settings) -> None:
    if not settings.ADMIN_EMAIL or not settings.ADMIN_PASSWORD:
        return
    remember_secret(settings.ADMIN_PASSWORD)
    db = get_session_factory()()
    try:
        lock_people(db)
        if user_count(db) > 0:
            return
        create_admin(db, settings.ADMIN_EMAIL, settings.ADMIN_PASSWORD)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def create_session_for_user(session: Session, user: User) -> AuthSession:
    now = utcnow()
    # Two sign-ins at once must not wait for each other's old rows.
    expired = select(AuthSession.id).where(AuthSession.expires_at <= now).with_for_update(skip_locked=True)
    session.execute(
        delete(AuthSession).where(AuthSession.id.in_(expired)).execution_options(synchronize_session=False)
    )
    auth_session = AuthSession(
        user_id=user.id,
        token=secrets.token_urlsafe(32),
        csrf_token=secrets.token_urlsafe(32),
        created_at=now,
        expires_at=now + SESSION_LIFETIME,
    )
    session.add(auth_session)
    session.flush()
    return auth_session


def set_password(session: Session, user: User, password: str, *, keep_session: uuid.UUID | None = None) -> int:
    """Store a new password and end the sessions of the person, except ``keep_session``. Return how many ended."""

    user.password_hash = hash_password(password)
    ended = delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.expires_at > utcnow())
    if keep_session is not None:
        ended = ended.where(AuthSession.id != keep_session)
    rows = session.scalars(ended.returning(AuthSession.id).execution_options(synchronize_session=False)).all()
    session.flush()
    return len(rows)


def load_session(request: Request) -> AuthSession | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    db = get_session_factory()()
    try:
        auth_session = db.scalar(
            select(AuthSession).where(AuthSession.token == token, AuthSession.expires_at > utcnow())
        )
        if auth_session is None:
            return None
        db.expunge(auth_session)
        return auth_session
    finally:
        db.close()


def delete_session(token: str) -> None:
    db = get_session_factory()()
    try:
        auth_session = db.scalar(select(AuthSession).where(AuthSession.token == token))
        if auth_session is not None:
            db.delete(auth_session)
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def authenticate(email: str, password: str) -> User | None:
    db = get_session_factory()()
    try:
        user = find_user_by_email(db, normalize_email(email))
        if user is None or not verify_password(user.password_hash, password):
            return None
        db.expunge(user)
        return user
    finally:
        db.close()
