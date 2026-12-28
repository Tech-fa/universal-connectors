from __future__ import annotations

from fastapi import APIRouter, Request, Response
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
from app.endpoint_docs import endpoint_docs
from app.errors import ApiError
from app.logging import remember_secret

router = APIRouter(prefix="/auth", tags=["Sign-in"])


class Credentials(BaseModel):
    email: str = Field(
        min_length=1,
        description="The email of the admin. Case and surrounding spaces do not matter.",
        examples=["admin@example.com"],
    )
    password: str = Field(
        min_length=1,
        description="The password of the admin.",
        examples=["made-up-password"],
        json_schema_extra={"format": "password"},
    )


CSRF_TOKEN_TEXT = "Send this in the `X-CSRF-Token` header of every write made with the session cookie."
CSRF_TOKEN_EXAMPLE = "made-up-csrf-token"


class SessionOut(BaseModel):
    signed_in: bool = Field(description="True when the session cookie is valid.", examples=[True])
    setup_required: bool = Field(
        description="True while no admin exists. Then `POST /api/auth/setup` creates the first one.",
        examples=[False],
    )
    email: str | None = Field(
        None, description="The email of the signed-in admin. Left out when not signed in.", examples=["admin@example.com"]
    )
    csrf_token: str | None = Field(
        None, description=f"{CSRF_TOKEN_TEXT} Left out when not signed in.", examples=[CSRF_TOKEN_EXAMPLE]
    )


class SignedInOut(BaseModel):
    email: str = Field(description="The email of the signed-in admin, in lowercase.", examples=["admin@example.com"])
    csrf_token: str = Field(description=CSRF_TOKEN_TEXT, examples=[CSRF_TOKEN_EXAMPLE])


class SignedOutOut(BaseModel):
    signed_out: bool = Field(description="Always true.", examples=[True])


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


@router.get(
    "/session",
    **endpoint_docs(
        summary="Read the web session",
        what="Says whether this browser is signed in, and whether the install still needs its first admin.",
        when="Use it when the web app opens, and to get the CSRF token for writes with the session cookie. A"
        " program with an API key does not need it.",
        side_effects="None. It only reads.",
        response=SessionOut,
    ),
)
def read_session(request: Request) -> dict[str, object]:
    return _session_payload(request)


@router.post(
    "/setup",
    **endpoint_docs(
        summary="Create the first admin",
        what="Creates the first admin account and signs this browser in.",
        when="Use it once, on a new install, while `setup_required` of `GET /api/auth/session` is true.",
        side_effects="Creates an account and a session, and sets the `uc_session` cookie. No email is sent.",
        errors={"setup_already_complete": "An admin exists already."},
        response=SignedInOut,
    ),
)
def setup(body: Credentials, response: Response) -> dict[str, object]:
    remember_secret(body.password)
    db = get_session_factory()()
    try:
        lock_first_admin(db)
        if user_count(db) > 0:
            raise ApiError("setup_already_complete")
        user = create_admin(db, body.email, body.password)
        auth_session = create_session_for_user(db, user)
        db.commit()
        set_session_cookie(response, auth_session.token)
        return {
            "email": user.email,
            "csrf_token": auth_session.csrf_token,
        }
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.post(
    "/sign-in",
    **endpoint_docs(
        summary="Sign in",
        what="Checks the email and password of an admin and starts a web session.",
        when="Use it to sign a person in to the web app. A program uses an API key instead.",
        side_effects="Creates a session and sets the `uc_session` cookie. A wrong password is counted: five"
        " within 15 minutes block the same email and address.",
        errors={
            "invalid_credentials": "The email or the password is wrong.",
            "rate_limited": "Five sign-ins failed within 15 minutes for this email and address.",
        },
        response=SignedInOut,
    ),
)
def sign_in(body: Credentials, request: Request, response: Response) -> dict[str, object]:
    remember_secret(body.password)
    email = normalize_email(body.email)
    ip = client_ip(request)
    if is_rate_limited(email, ip):
        raise ApiError(
            "rate_limited",
            "Too many failed sign-in attempts.",
            hint="Wait 15 minutes, then sign in again.",
        )

    user = authenticate(email, body.password)
    if user is None:
        record_failure(email, ip)
        raise ApiError("invalid_credentials")

    clear_failures(email, ip)
    db = get_session_factory()()
    try:
        stored = find_user_by_email(db, email)
        if stored is None:
            raise ApiError("invalid_credentials")
        auth_session = create_session_for_user(db, stored)
        db.commit()
        set_session_cookie(response, auth_session.token)
        return {"email": stored.email, "csrf_token": auth_session.csrf_token}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.post(
    "/sign-out",
    **endpoint_docs(
        summary="Sign out",
        what="Ends the web session of this browser.",
        when="Use it when a person leaves the web app.",
        side_effects="Deletes the session and clears the `uc_session` cookie. API keys keep working.",
        response=SignedOutOut,
    ),
)
def sign_out(request: Request, response: Response) -> dict[str, bool]:
    token = request.cookies.get("uc_session")
    if token:
        delete_session(token)
    clear_session_cookie(response)
    return {"signed_out": True}
