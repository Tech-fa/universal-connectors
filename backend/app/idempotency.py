"""Honour Idempotency-Key on write endpoints.

A key belongs to the caller, the method and the path. The same key and body within
24 hours return the first answer. A different body, or a first request that is still
running, is 409. An answer that says the work did not run and may be tried again is
not stored, so the same key can run the work later. A 409 conflict stays stored,
because the work may already have run.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta
from typing import Any, NoReturn

from fastapi import FastAPI, Request
from sqlalchemy import (
    DateTime,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    delete,
    select,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.db import Base, get_session_factory
from app.errors import ApiError
from app.jobs import register_handler, schedule
from app.jobs.models import STATUS_QUEUED, STATUS_RUNNING, Job
from app.jobs.queue import utcnow

HEADER = "Idempotency-Key"
MAX_KEY_LENGTH = 255
TTL = timedelta(hours=24)
STATE_IN_PROGRESS = "in_progress"
STATE_COMPLETED = "completed"
RETENTION_JOB = "idempotency.retention"
RETENTION_INTERVAL = timedelta(days=1)
UNIQUE_SCOPE = "uq_idempotency_keys_scope"
# The work did not run. After the wait, reconnect, resume or grant, the same key may run it.
RETRY_LATER_CODES = frozenset(
    {
        "rate_limited",
        "integration_disconnected",
        "integration_paused",
        "integration_not_ready",
        "provider_scope_missing",
    }
)


class IdempotencyKey(Base):
    """One stored write, keyed by caller, method, path and Idempotency-Key."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("caller", "method", "path", "key", name=UNIQUE_SCOPE),
        Index("ix_idempotency_keys_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    caller: Mapped[str] = mapped_column(String(80), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(String(MAX_KEY_LENGTH), nullable=False)
    body_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    response_content_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IdempotentReplay(Exception):
    """The first answer for this key, returned without running the handler again."""

    def __init__(self, status_code: int, body: bytes, content_type: str | None) -> None:
        self.status_code = status_code
        self.body = body
        self.content_type = content_type
        super().__init__("idempotent replay")


def caller_of(request: Request) -> str:
    """Return the caller this key belongs to: the API key, or the signed-in user."""

    api_key = getattr(request.state, "api_key", None)
    if api_key is not None:
        return f"key:{api_key.id}"
    session = getattr(request.state, "auth_session", None)
    if session is not None:
        return f"user:{session.user_id}"
    raise ApiError("invalid_api_key", headers={"WWW-Authenticate": "Bearer"})


def _header_value(request: Request) -> str | None:
    raw = request.headers.get(HEADER)
    if raw is None:
        return None
    value = raw.strip()
    if not value or len(value) > MAX_KEY_LENGTH or any(ord(char) < 32 for char in value):
        raise ApiError(
            "invalid_request",
            "Idempotency-Key is not valid.",
            hint="Send a non-empty Idempotency-Key of at most 255 characters.",
        )
    return value


def refuse_idempotency_key(request: Request) -> None:
    """Refuse the header on a write that returns a secret, so the secret is never stored."""

    if request.headers.get(HEADER) is not None:
        raise ApiError(
            "invalid_request",
            "This call returns a secret and does not accept Idempotency-Key.",
            hint="Send the call without Idempotency-Key. A retry creates a new secret.",
        )


def _expired(created_at: datetime, now: datetime) -> bool:
    return created_at <= now - TTL


def _replay_or_refuse(row: IdempotencyKey, body_hash: str) -> NoReturn:
    if row.body_hash != body_hash:
        raise ApiError("idempotency_key_reused")
    if row.state == STATE_IN_PROGRESS:
        raise ApiError("idempotency_in_progress")
    raise IdempotentReplay(
        row.response_status or 200,
        row.response_body or b"",
        row.response_content_type,
    )


def _claim(caller: str, method: str, path: str, key: str, body_hash: str) -> uuid.UUID:
    now = utcnow()
    cutoff = now - TTL
    for _ in range(3):
        record_id = uuid.uuid4()
        with get_session_factory()() as session:
            session.execute(
                delete(IdempotencyKey).where(
                    IdempotencyKey.caller == caller,
                    IdempotencyKey.method == method,
                    IdempotencyKey.path == path,
                    IdempotencyKey.key == key,
                    IdempotencyKey.created_at <= cutoff,
                )
            )
            inserted = session.execute(
                insert(IdempotencyKey)
                .values(
                    id=record_id,
                    caller=caller,
                    method=method,
                    path=path,
                    key=key,
                    body_hash=body_hash,
                    state=STATE_IN_PROGRESS,
                    created_at=now,
                )
                .on_conflict_do_nothing(constraint=UNIQUE_SCOPE)
                .returning(IdempotencyKey.id)
            ).scalar_one_or_none()
            if inserted is not None:
                session.commit()
                return inserted
            row = session.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.caller == caller,
                    IdempotencyKey.method == method,
                    IdempotencyKey.path == path,
                    IdempotencyKey.key == key,
                )
            )
            session.commit()
        if row is None or _expired(row.created_at, now):
            continue
        _replay_or_refuse(row, body_hash)
    raise ApiError("idempotency_in_progress")


async def require_idempotency(request: Request) -> None:
    """Route dependency: replay, refuse, or claim this Idempotency-Key before the handler."""

    key = _header_value(request)
    if key is None:
        return
    body = await request.body()
    body_hash = hashlib.sha256(body).hexdigest()
    record_id = await run_in_threadpool(
        _claim, caller_of(request), request.method, request.url.path, key, body_hash
    )
    request.state.idempotency_id = record_id


def _error_code(body: bytes) -> str | None:
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if isinstance(error, dict) and isinstance(error.get("code"), str):
        code: str = error["code"]
        return code
    return None


def _store_answer(status_code: int, body: bytes) -> bool:
    """Keep the answer unless it says the work did not run and may be tried again."""

    if status_code >= 500 or status_code == 429:
        return False
    return _error_code(body) not in RETRY_LATER_CODES


def finish_idempotency(
    record_id: uuid.UUID, status_code: int, body: bytes, content_type: str | None
) -> None:
    """Store a finished answer, or drop the claim when the work may be tried again."""

    with get_session_factory()() as session:
        if not _store_answer(status_code, body):
            session.execute(delete(IdempotencyKey).where(IdempotencyKey.id == record_id))
        else:
            row = session.get(IdempotencyKey, record_id)
            if row is not None:
                row.state = STATE_COMPLETED
                row.response_status = status_code
                row.response_body = body
                row.response_content_type = content_type
        session.commit()


async def _handle_replay(_request: Request, exc: IdempotentReplay) -> Response:
    headers = {}
    if exc.content_type:
        headers["content-type"] = exc.content_type
    return Response(content=exc.body, status_code=exc.status_code, headers=headers)


class IdempotencyMiddleware:
    """After a claimed write, store the answer or drop it so the caller can retry."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        status = 500
        chunks: list[bytes] = []
        content_type: str | None = None

        async def send_and_capture(message: Message) -> None:
            nonlocal status, content_type
            if message["type"] == "http.response.start":
                status = int(message["status"])
                for name, value in message.get("headers", []):
                    if name.lower() == b"content-type":
                        content_type = value.decode("latin-1")
                        break
            elif message["type"] == "http.response.body":
                # Only a claimed write needs the body later. Other answers, including
                # streamed downloads, must not be held in memory.
                if scope.get("state", {}).get("idempotency_id") is not None:
                    chunks.append(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, receive, send_and_capture)
        finally:
            record_id = scope.get("state", {}).get("idempotency_id")
            if record_id is not None:
                await run_in_threadpool(
                    finish_idempotency, record_id, status, b"".join(chunks), content_type
                )


def install_idempotency(app: FastAPI) -> None:
    app.add_exception_handler(IdempotentReplay, _handle_replay)  # type: ignore[arg-type]


def _job_exists(*statuses: str) -> bool:
    with get_session_factory()() as session:
        found = session.scalar(
            select(Job.id).where(Job.type == RETENTION_JOB, Job.status.in_(statuses)).limit(1)
        )
    return found is not None


def start_retention() -> None:
    """Queue the first run, unless one is waiting or was interrupted and will be resumed."""

    if not _job_exists(STATUS_QUEUED, STATUS_RUNNING):
        schedule(RETENTION_JOB, utcnow())


def run_retention_job(_payload: dict[str, Any]) -> dict[str, Any]:
    now = utcnow()
    if not _job_exists(STATUS_QUEUED):
        schedule(RETENTION_JOB, now + RETENTION_INTERVAL)
    cutoff = now - TTL
    with get_session_factory()() as session:
        deleted = session.scalars(
            delete(IdempotencyKey)
            .where(IdempotencyKey.created_at <= cutoff)
            .returning(IdempotencyKey.id)
        ).all()
        session.commit()
    return {"deleted": len(deleted)}


register_handler(RETENTION_JOB, run_retention_job)
