from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from app.auth.errors import invalid_api_key
from app.auth.models import User
from app.auth.passwords import verify_password
from app.auth.rate_limit import clear_failures, is_rate_limited, record_failure
from app.auth.scopes import require_all_integrations
from app.auth.service import (
    SESSION_LIFETIME,
    authenticate,
    clear_session_cookie,
    client_ip,
    create_admin,
    create_session_for_user,
    delete_session,
    load_session,
    lock_people,
    normalize_email,
    set_password,
    set_session_cookie,
    setup_required,
    user_count,
)
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.errors import ApiError
from app.logging import remember_secret
from app.people.service import INVITE_LIFETIME, accept_invite, find_invite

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


class InviteToken(BaseModel):
    token: str = Field(
        min_length=1, description="The part of the invite link after `#`.", examples=["made-up-invite-token"]
    )


class AcceptInvite(InviteToken):
    password: str = Field(
        min_length=1,
        description="The password the person chooses.",
        examples=["made-up-password"],
        json_schema_extra={"format": "password"},
    )


class OpenInviteOut(BaseModel):
    email: str = Field(description="The email of the account that the link makes.", examples=["sam@example.com"])
    expires_at: datetime = Field(description="When the link stops working.", examples=["2026-01-09T03:04:05+00:00"])


class ChangePassword(BaseModel):
    current_password: str = Field(
        min_length=1,
        description="The password that works now.",
        examples=["made-up-password"],
        json_schema_extra={"format": "password"},
    )
    new_password: str = Field(
        min_length=1,
        description="The password to use from now on.",
        examples=["another-made-up-password"],
        json_schema_extra={"format": "password"},
    )


class PasswordChangedOut(BaseModel):
    changed: bool = Field(description="Always true.", examples=[True])
    ended_sessions: int = Field(
        description="How many other browsers of this person were signed out.", examples=[1]
    )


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
        lock_people(db)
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
        side_effects="Creates a session and sets the `uc_session` cookie. The session ends after"
        f" {SESSION_LIFETIME.days} days. A wrong password is counted: five"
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
        # The password was checked before this lock. If it changed since, the session would outlive the old one.
        stored = db.get(User, user.id, with_for_update={"read": True})
        if stored is None or stored.password_hash != user.password_hash:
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


@router.post(
    "/invite",
    **endpoint_docs(
        summary="Read an invite",
        what="Says for which email an invite link is, when the link still works.",
        when="Use it when a person opens an invite link, before they choose a password. The token is in the body,"
        " so that it is in no address and no log.",
        side_effects="None. It only reads. The link can still be used.",
        errors={"invalid_invite": "The link was used, changed or cancelled, or has expired."},
        response=OpenInviteOut,
    ),
)
def read_invite(body: InviteToken) -> dict[str, object]:
    with get_session_factory()() as db:
        invite = find_invite(db, body.token)
        return {"email": invite.email, "expires_at": invite.expires_at.isoformat()}


@router.post(
    "/accept-invite",
    **endpoint_docs(
        summary="Join with an invite",
        what="Creates the account of an invited person and signs this browser in.",
        when=f"Use it once, within {INVITE_LIFETIME.days} days after the invite was made.",
        side_effects="Creates an account and a session, and sets the `uc_session` cookie. The link stops working.",
        errors={"invalid_invite": "The link was used, changed or cancelled, or has expired."},
        response=SignedInOut,
    ),
)
def join(body: AcceptInvite, response: Response) -> dict[str, object]:
    remember_secret(body.password)
    with get_session_factory().begin() as db:
        user = accept_invite(db, body.token, body.password)
        auth_session = create_session_for_user(db, user)
        answer: dict[str, object] = {"email": user.email, "csrf_token": auth_session.csrf_token}
        token = auth_session.token
    set_session_cookie(response, token)
    return answer


@router.post(
    "/password",
    dependencies=[Depends(require_all_integrations("manage"))],
    **endpoint_docs(
        summary="Change your password",
        what="Changes the password of the signed-in person.",
        when="Use it to choose a new password. A person who forgot theirs runs `connectors reset-password` on the"
        " server.",
        side_effects="Signs the person out of every other browser. This one stays signed in. API keys keep"
        " working. A wrong current password counts as a failed sign-in.",
        errors={
            "invalid_credentials": "`current_password` is wrong.",
            "rate_limited": "Five wrong passwords within 15 minutes for this person and address.",
        },
        response=PasswordChangedOut,
    ),
)
def change_password(body: ChangePassword, request: Request) -> dict[str, object]:
    remember_secret(body.current_password)
    remember_secret(body.new_password)
    auth_session = request.state.auth_session
    ip = client_ip(request)
    with get_session_factory().begin() as db:
        user = db.get(User, auth_session.user_id, with_for_update=True)
        if user is None:
            raise invalid_api_key()
        if is_rate_limited(user.email, ip):
            raise ApiError(
                "rate_limited", "Too many wrong passwords.", hint="Wait 15 minutes, then try again."
            )
        if not verify_password(user.password_hash, body.current_password):
            record_failure(user.email, ip)
            raise ApiError(
                "invalid_credentials", "The current password is not correct.", hint="Check it, then try again."
            )
        clear_failures(user.email, ip)
        ended = set_password(db, user, body.new_password, keep_session=auth_session.id)
    return {"changed": True, "ended_sessions": ended}
