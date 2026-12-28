from __future__ import annotations

import secrets
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from app.auth.models import AuthSession, User
from app.auth.passwords import hash_password, verify_password
from app.db import get_session_factory
from app.logging import remember_secret
from app.settings import Settings, load_settings

SESSION_COOKIE = "uc_session"
CSRF_HEADER = "X-CSRF-Token"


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


def lock_first_admin(session: Session) -> None:
    # Empty tables have no rows to lock, so serialize first-admin creation.
    session.execute(text("LOCK TABLE users IN EXCLUSIVE MODE"))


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
        lock_first_admin(db)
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
    auth_session = AuthSession(
        user_id=user.id,
        token=secrets.token_urlsafe(32),
        csrf_token=secrets.token_urlsafe(32),
        created_at=utcnow(),
    )
    session.add(auth_session)
    session.flush()
    return auth_session


def load_session(request: Request) -> AuthSession | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    db = get_session_factory()()
    try:
        auth_session = db.scalar(select(AuthSession).where(AuthSession.token == token))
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
