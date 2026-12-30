from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth.models import User
from app.auth.scopes import current_user_id, require_all_integrations
from app.auth.service import clear_session_cookie, utcnow
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.idempotency import refuse_idempotency_key, require_idempotency
from app.pagination import ListPage, PageOf, PageParams, paginate
from app.people.models import Invite
from app.people.service import (
    INVITE_LIFETIME,
    MAX_EMAIL_LENGTH,
    active_key_counts,
    cancel_invite,
    create_invite,
    invite_link,
    remove_person,
)

# People belong to the account, not to one integration. The auth middleware refuses an API key here,
# so a leaked key cannot make itself an account.
router = APIRouter(
    prefix="/people",
    dependencies=[Depends(require_all_integrations("read", write="manage"))],
    tags=["People"],
)

PERSON_ID_EXAMPLE = "2f6b1f0e-3c1d-4b6a-9d53-0a1b2c3d4e5f"
INVITE_ID_EXAMPLE = "5d0c7a52-8e0b-4f1c-a7d6-1b2c3d4e5f60"
PersonId = Annotated[
    UUID, Path(description="The `id` of the person, from `GET /api/people`.", examples=[PERSON_ID_EXAMPLE])
]
InviteId = Annotated[
    UUID, Path(description="The `id` of the invite, from `GET /api/people/invites`.", examples=[INVITE_ID_EXAMPLE])
]
INVITE_DAYS = INVITE_LIFETIME.days


class PersonOut(BaseModel):
    id: UUID = Field(description="The id of the person.", examples=[PERSON_ID_EXAMPLE])
    email: str = Field(description="The email the person signs in with.", examples=["sam@example.com"])
    created_at: datetime = Field(description="When the account was made.", examples=["2026-01-02T03:04:05+00:00"])
    is_you: bool = Field(description="True for the person who makes this call.", examples=[False])
    active_api_keys: int = Field(
        description="How many API keys of this person work now. They stop when the person is removed.", examples=[2]
    )


class InviteOut(BaseModel):
    id: UUID = Field(description="The id of the invite. It is not a secret.", examples=[INVITE_ID_EXAMPLE])
    email: str = Field(description="The email of the account that the link makes.", examples=["sam@example.com"])
    invited_by: str = Field(description="The email of the admin who made the invite.", examples=["admin@example.com"])
    created_at: datetime = Field(description="When the invite was made.", examples=["2026-01-02T03:04:05+00:00"])
    expires_at: datetime = Field(description="When the link stops working.", examples=["2026-01-09T03:04:05+00:00"])
    status: Literal["pending", "expired"] = Field(
        description="`expired` links are refused. Invite the same email again to get a new link.", examples=["pending"]
    )


class InviteCreatedOut(InviteOut):
    link: str = Field(
        description="The link to give to the person. It is shown only in this answer.",
        examples=["https://connectors.example/invite#made-up-token"],
    )


class CreateInviteRequest(BaseModel):
    email: str = Field(
        min_length=1,
        description="The email the new person will sign in with. Case and surrounding spaces do not matter."
        f" At most {MAX_EMAIL_LENGTH} characters.",
        examples=["sam@example.com"],
    )


class PersonRemovedOut(BaseModel):
    removed: bool = Field(description="Always true.", examples=[True])
    stopped_api_keys: int = Field(
        description="How many API keys of the person worked until now and are refused from now on.", examples=[2]
    )


class InviteCancelledOut(BaseModel):
    cancelled: bool = Field(description="Always true.", examples=[True])


def _serialize_invite(invite: Invite) -> dict[str, Any]:
    return {
        "id": str(invite.id),
        "email": invite.email,
        "invited_by": invite.inviter.email,
        "created_at": invite.created_at.isoformat(),
        "expires_at": invite.expires_at.isoformat(),
        "status": "pending" if invite.expires_at > utcnow() else "expired",
    }


@router.get(
    "",
    **endpoint_docs(
        summary="List the people",
        what="Returns everyone who has an account, the oldest account first.",
        when="Use it to see who can sign in, and before removing a person, to see how many API keys would stop.",
        side_effects="None. It only reads.",
        response=PageOf[PersonOut],
    ),
)
def list_people(request: Request, page: PageParams) -> ListPage:
    you = current_user_id(request)
    with get_session_factory()() as db:
        keys = active_key_counts(db, utcnow())

        def serialize(user: User) -> dict[str, Any]:
            return {
                "id": str(user.id),
                "email": user.email,
                "created_at": user.created_at.isoformat(),
                "is_you": user.id == you,
                "active_api_keys": keys.get(user.id, 0),
            }

        return paginate(
            db, select(User), page, sort=User.created_at, row_id=User.id, serialize=serialize, descending=False
        )


@router.get(
    "/invites",
    **endpoint_docs(
        summary="List the open invites",
        what="Returns the invites that were not used yet, newest first. The links are not returned.",
        when="Use it to see who did not join yet, and to get the id of an invite to cancel.",
        side_effects="None. It only reads.",
        response=PageOf[InviteOut],
    ),
)
def list_invites(page: PageParams) -> ListPage:
    with get_session_factory()() as db:
        return paginate(
            db, select(Invite), page, sort=Invite.created_at, row_id=Invite.id, serialize=_serialize_invite
        )


@router.post(
    "/invites",
    dependencies=[Depends(refuse_idempotency_key)],
    **endpoint_docs(
        summary="Invite a person",
        what=f"Creates a link that makes one account for this email. It works once, for {INVITE_DAYS} days.",
        when="Use it to add a person. The app sends no email, so give them the link yourself, in a private way:"
        " whoever opens it first gets the account.",
        side_effects="An older link for the same email stops working. The account exists only after the person"
        " chose a password. Everyone is an admin.",
        errors={
            "invalid_request": "`email` is not an email address.",
            "conflict": "A person with this email already has an account.",
        },
        response=InviteCreatedOut,
        status_code=201,
    ),
)
def invite_person(body: CreateInviteRequest, request: Request) -> dict[str, Any]:
    with get_session_factory().begin() as db:
        invite, token = create_invite(db, invited_by=current_user_id(request), email=body.email)
        db.refresh(invite)
        return {**_serialize_invite(invite), "link": invite_link(token)}


@router.delete(
    "/invites/{invite_id}",
    dependencies=[Depends(require_idempotency)],
    **endpoint_docs(
        summary="Cancel an invite",
        what="Deletes an invite that was not used yet.",
        when="Use it when a link went to the wrong person or is no longer needed.",
        side_effects="The link is refused from now on.",
        errors={"not_found": "The invite was used, cancelled or replaced."},
        response=InviteCancelledOut,
    ),
)
def delete_invite(invite_id: InviteId) -> dict[str, bool]:
    with get_session_factory().begin() as db:
        cancel_invite(db, invite_id)
    return {"cancelled": True}


@router.delete(
    "/{person_id}",
    dependencies=[Depends(require_idempotency)],
    **endpoint_docs(
        summary="Remove a person",
        what="Deletes the account of a person, or your own.",
        when="Use it when a person must not have access any more. First read `active_api_keys` of the person in"
        " `GET /api/people`: programs that use those keys need a new key from someone else.",
        side_effects="Cannot be undone. Ends the sessions of the person, stops every API key the person made, and"
        " cancels the invites the person made. Integrations and stored records stay.",
        errors={
            "person_not_found": "Nobody has this id.",
            "last_admin": "This is the only account. Without it, nobody could sign in.",
        },
        response=PersonRemovedOut,
    ),
)
def delete_person(person_id: PersonId, request: Request, response: Response) -> dict[str, Any]:
    you = current_user_id(request)
    with get_session_factory().begin() as db:
        stopped = remove_person(db, removed_by=you, user_id=person_id)
    if person_id == you:
        clear_session_cookie(response)
    return {"removed": True, "stopped_api_keys": stopped}
