from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.auth.models import User
from app.auth.rate_limit import clear_failures, is_rate_limited, record_failure
from app.auth.service import (
    authenticate,
    clear_session_cookie,
    client_ip,
    create_admin,
    create_session_for_user,
    delete_session,
    find_user_by_email,
    load_session,
    lock_first_admin,
    normalize_email,
    set_session_cookie,
    setup_required,
    user_count,
)
from app.db import get_session_factory

router = APIRouter(prefix="/auth")


class Credentials(BaseModel):
    email: str = Field(min_length=1)
    password: str = Field(min_length=1)


def _session_payload(request: Request) -> dict[str, object]:
    needs_setup = setup_required()
    auth_session = load_session(request)
    if auth_session is None:
        return {"signed_in": False, "setup_required": needs_setup}
    db = get_session_factory()()
    try:
        user = db.get(User, auth_session.user_id)
        email = user.email if user is not None else None
    finally:
        db.close()
    return {
        "signed_in": True,
        "setup_required": False,
        "email": email,
        "csrf_token": auth_session.csrf_token,
    }


@router.get("/session")
def read_session(request: Request) -> dict[str, object]:
    return _session_payload(request)


@router.post("/setup")
def setup(body: Credentials, response: Response) -> dict[str, object]:
    db = get_session_factory()()
    try:
        lock_first_admin(db)
        if user_count(db) > 0:
            raise HTTPException(status_code=409, detail="Setup is already complete")
        user = create_admin(db, body.email, body.password)
        auth_session = create_session_for_user(db, user)
        db.commit()
        set_session_cookie(response, auth_session.token)
        return {
            "email": user.email,
            "csrf_token": auth_session.csrf_token,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.post("/sign-in")
def sign_in(body: Credentials, request: Request, response: Response) -> dict[str, object]:
    email = normalize_email(body.email)
    ip = client_ip(request)
    if is_rate_limited(email, ip):
        raise HTTPException(status_code=429, detail="Too many sign-in attempts")

    user = authenticate(email, body.password)
    if user is None:
        record_failure(email, ip)
        raise HTTPException(status_code=401, detail="Invalid email or password")

    clear_failures(email, ip)
    db = get_session_factory()()
    try:
        stored = find_user_by_email(db, email)
        if stored is None:
            raise HTTPException(status_code=401, detail="Invalid email or password")
        auth_session = create_session_for_user(db, stored)
        db.commit()
        set_session_cookie(response, auth_session.token)
        return {"email": stored.email, "csrf_token": auth_session.csrf_token}
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.post("/sign-out")
def sign_out(request: Request, response: Response) -> dict[str, bool]:
    token = request.cookies.get("uc_session")
    if token:
        delete_session(token)
    clear_session_cookie(response)
    return {"signed_out": True}
