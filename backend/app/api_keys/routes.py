from __future__ import annotations

from datetime import datetime
from typing import Any, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api_keys.service import (
    ApiKeyError,
    create_api_key,
    get_api_key,
    list_api_keys,
    normalize_scopes,
    revoke_api_key,
    rotate_api_key,
    serialize_key,
)
from app.auth.scopes import check_all_integrations, check_permission, current_user_id
from app.db import get_session_factory


def _check_scope(request: Request) -> None:
    # Keys belong to the account, not to one integration.
    check_permission(request, "read" if request.method == "GET" else "manage")
    check_all_integrations(request)


router = APIRouter(prefix="/keys", dependencies=[Depends(_check_scope)])


class CreateKeyRequest(BaseModel):
    name: str = Field(min_length=1)
    scopes: dict[str, Any]
    expires_at: datetime | None = None


class RotateKeyRequest(BaseModel):
    grace_days: int


def _check_grant(request: Request, permissions: list[str]) -> None:
    """A key must not hand out a permission it does not have."""

    for permission in permissions:
        check_permission(request, permission)


def _raise(exc: ApiKeyError) -> NoReturn:
    raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("")
def list_keys(request: Request) -> dict[str, list[dict[str, Any]]]:
    db = get_session_factory()()
    try:
        keys = list_api_keys(db, current_user_id(request))
        return {"keys": [serialize_key(api_key) for api_key in keys]}
    finally:
        db.close()


@router.post("", status_code=201)
def create_key(body: CreateKeyRequest, request: Request) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        _check_grant(request, normalize_scopes(body.scopes)["permissions"])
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
    except ApiKeyError as exc:
        db.rollback()
        _raise(exc)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.get("/{key_id}")
def get_key(key_id: UUID, request: Request) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        api_key = get_api_key(db, current_user_id(request), key_id)
        return serialize_key(api_key)
    except ApiKeyError as exc:
        _raise(exc)
    finally:
        db.close()


@router.post("/{key_id}/revoke")
def revoke_key(key_id: UUID, request: Request) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        api_key = revoke_api_key(db, current_user_id(request), key_id)
        db.commit()
        db.refresh(api_key)
        return serialize_key(api_key)
    except ApiKeyError as exc:
        db.rollback()
        _raise(exc)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.post("/{key_id}/rotate")
def rotate_key(key_id: UUID, body: RotateKeyRequest, request: Request) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        user_id = current_user_id(request)
        _check_grant(request, get_api_key(db, user_id, key_id).scopes["permissions"])
        _old_key, new_key, full_key = rotate_api_key(
            db, user_id, key_id, body.grace_days
        )
        db.commit()
        db.refresh(new_key)
        return serialize_key(new_key, full_key=full_key)
    except ApiKeyError as exc:
        db.rollback()
        _raise(exc)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
