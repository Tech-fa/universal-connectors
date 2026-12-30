from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, Field, WithJsonSchema

from app.api_keys.models import ApiKey
from app.api_keys.service import (
    MAX_NAME_LENGTH,
    api_keys_query,
    create_api_key,
    get_api_key,
    normalize_scopes,
    revoke_api_key,
    rotate_api_key,
    serialize_key,
)
from app.auth.scopes import check_permission, current_user_id, require_all_integrations
from app.auth.service import hold_user
from app.db import get_session_factory
from app.endpoint_docs import endpoint_docs
from app.idempotency import refuse_idempotency_key, require_idempotency
from app.pagination import ListPage, PageOf, PageParams, paginate

# Keys belong to the account, not to one integration.
router = APIRouter(
    prefix="/keys",
    dependencies=[Depends(require_all_integrations("read", write="manage"))],
    tags=["API keys"],
)

KEY_ID_EXAMPLE = "9b2f1c34-5a6d-4e7f-8a9b-0c1d2e3f4a5b"
KeyId = Annotated[UUID, Path(description="The `id` of the API key, from `GET /api/keys`.", examples=[KEY_ID_EXAMPLE])]


class KeyScopes(BaseModel):
    """The shape of ``scopes``, for the API description. ``normalize_scopes`` checks it."""

    integrations: str | list[str] = Field(
        description="What the key reaches: `all`, the slug of one connector, or a list of integration ids.",
        examples=["all"],
    )
    permissions: list[Literal["read", "write", "manage"]] = Field(
        min_length=1,
        description="What the key may do. `read` reads, `write` calls connector endpoints that change something,"
        " `manage` changes integrations. They do not include each other.",
        examples=[["read", "write"]],
    )


class KeyOut(BaseModel):
    id: UUID = Field(description="The id of the key. It is not a secret.", examples=[KEY_ID_EXAMPLE])
    name: str = Field(description="The name the admin gave the key.", examples=["Support agent"])
    prefix: str = Field(
        description="The 8 characters after `ck_`, to recognise the key.", examples=["Ab3dEf6h"]
    )
    scopes: KeyScopes = Field(description="What the key may do, and on which integrations.")
    created_at: datetime = Field(description="When the key was created.", examples=["2026-01-02T03:04:05+00:00"])
    last_used_at: datetime | None = Field(
        description="When the key was last accepted. Null when it was never used.",
        examples=[None, "2026-01-03T08:00:00+00:00"],
    )
    expires_at: datetime | None = Field(
        description="When the key stops working. Null when it does not expire.",
        examples=["2027-01-01T00:00:00+00:00"],
    )
    status: Literal["active", "expired", "revoked"] = Field(
        description="`active` keys work. A replaced key stays `active` until its grace period ends.",
        examples=["active"],
    )


class KeyCreatedOut(KeyOut):
    key: str = Field(
        description="The full API key. It is shown only in this answer, so store it now.",
        examples=["ck_Ab3dEf6h_made-up-secret-that-is-not-a-key"],
    )


class CreateKeyRequest(BaseModel):
    name: str = Field(
        min_length=1,
        description=f"A name to recognise the key by, at most {MAX_NAME_LENGTH} characters.",
        examples=["Support agent"],
        json_schema_extra={"maxLength": MAX_NAME_LENGTH},
    )
    scopes: Annotated[dict[str, Any], WithJsonSchema(KeyScopes.model_json_schema())] = Field(
        description="What the key may do, and on which integrations."
    )
    expires_at: datetime | None = Field(
        None,
        description="When the key stops working. It must be in the future. Leave out for a key that does not expire.",
        examples=["2027-01-01T00:00:00Z"],
    )


class RotateKeyRequest(BaseModel):
    grace_days: int = Field(
        description="How many days the old key keeps working, 0 to 7. With 0 it stops at once.",
        examples=[2],
        json_schema_extra={"minimum": 0, "maximum": 7},
    )


def _check_grant(request: Request, permissions: list[str]) -> None:
    """A key must not hand out a permission it does not have."""

    for permission in permissions:
        check_permission(request, permission)


@router.get(
    "",
    **endpoint_docs(
        summary="List your API keys",
        what="Returns the API keys of the signed-in admin, newest first. The secret part is never returned.",
        when="Use it to see which keys exist, when they were last used, and to get a key id.",
        side_effects="None. It only reads.",
        response=PageOf[KeyOut],
    ),
)
def list_keys(request: Request, page: PageParams) -> ListPage:
    """Return the caller's newest keys first."""

    with get_session_factory()() as db:
        return paginate(
            db,
            api_keys_query(current_user_id(request)),
            page,
            sort=ApiKey.created_at,
            row_id=ApiKey.id,
            serialize=serialize_key,
        )


@router.post(
    "",
    dependencies=[Depends(refuse_idempotency_key)],
    **endpoint_docs(
        summary="Create an API key",
        what="Creates an API key with the given scopes and returns the full key once.",
        when="Use it to give a program access. Give it only the permissions and integrations it needs.",
        side_effects="A new key works at once. Every repeated call creates one more key.",
        errors={
            "invalid_request": "The name is blank or too long, `scopes` is not valid, or `expires_at` is in the past."
        },
        response=KeyCreatedOut,
        status_code=201,
    ),
)
def create_key(body: CreateKeyRequest, request: Request) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        _check_grant(request, normalize_scopes(body.scopes)["permissions"])
        hold_user(db, current_user_id(request))
        api_key, full_key = create_api_key(
            db,
            user_id=current_user_id(request),
            name=body.name,
            scopes=body.scopes,
            expires_at=body.expires_at,
        )
        db.commit()
        db.refresh(api_key)
        return serialize_key(api_key, full_key=full_key)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.get(
    "/{key_id}",
    **endpoint_docs(
        summary="Read one API key",
        what="Returns one API key of the signed-in admin. The secret part is never returned.",
        when="Use it to check the status, scopes or last use of a key you have the id of.",
        side_effects="None. It only reads.",
        errors={"api_key_not_found": "None of your API keys has this id."},
        response=KeyOut,
    ),
)
def get_key(key_id: KeyId, request: Request) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        api_key = get_api_key(db, current_user_id(request), key_id)
        return serialize_key(api_key)
    finally:
        db.close()


@router.post(
    "/{key_id}/revoke",
    dependencies=[Depends(require_idempotency)],
    **endpoint_docs(
        summary="Revoke an API key",
        what="Stops an API key for good and returns it. A key that is revoked already is returned unchanged.",
        when="Use it when a key leaked or is no longer needed. To replace a key without a gap, rotate it.",
        side_effects="Every program that uses the key is refused with `revoked_api_key` at once. It cannot be undone.",
        errors={"api_key_not_found": "None of your API keys has this id."},
        response=KeyOut,
    ),
)
def revoke_key(key_id: KeyId, request: Request) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        api_key = revoke_api_key(db, current_user_id(request), key_id)
        db.commit()
        db.refresh(api_key)
        return serialize_key(api_key)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.post(
    "/{key_id}/rotate",
    dependencies=[Depends(refuse_idempotency_key)],
    **endpoint_docs(
        summary="Replace an API key",
        what="Creates a new key with the same name, scopes and expiry, and returns the full new key once.",
        when="Use it to change a key regularly, or to replace it without stopping the program that uses it.",
        side_effects="The old key stops after `grace_days` days, or at once with 0. Every repeated call creates"
        " one more key.",
        errors={
            "api_key_not_found": "None of your API keys has this id.",
            "invalid_request": "`grace_days` is not from 0 to 7, or the key is expired or revoked.",
        },
        response=KeyCreatedOut,
    ),
)
def rotate_key(key_id: KeyId, body: RotateKeyRequest, request: Request) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        user_id = current_user_id(request)
        hold_user(db, user_id)
        _check_grant(request, get_api_key(db, user_id, key_id).scopes["permissions"])
        _old_key, new_key, full_key = rotate_api_key(
            db, user_id, key_id, body.grace_days
        )
        db.commit()
        db.refresh(new_key)
        return serialize_key(new_key, full_key=full_key)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
