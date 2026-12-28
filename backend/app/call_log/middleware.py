"""Record every management and connector API call, without bodies, query strings or credentials."""

from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api_keys.service import PREFIX_LENGTH, SECRET_LENGTH
from app.auth.middleware import INTEGRATION_PATH
from app.call_log.models import MAX_METHOD_LENGTH, MAX_REQUEST_ID_LENGTH, ApiCall
from app.db import get_session_factory

REQUEST_ID_HEADER = "X-Request-Id"
MAX_PATH_LENGTH = 2048

_REQUEST_ID = re.compile(rf"[A-Za-z0-9._:-]{{1,{MAX_REQUEST_ID_LENGTH}}}")
_INTEGRATION_ID = re.compile(
    r"^/(?:api/integrations|[^/]+-integration)/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:/|$)",
    re.IGNORECASE,
)
# A key can end up in the path or the request id by mistake. A whole key is found anywhere, a part
# of one only at the start of a word, so that "callback_42" or "stock_items" is left alone.
_KEY = re.compile(
    rf"ck_[A-Za-z0-9_-]{{{PREFIX_LENGTH}}}_[A-Za-z0-9_-]{{{SECRET_LENGTH},}}"
    r"|(?<![A-Za-z0-9])ck_[A-Za-z0-9_-]+"
)

logger = logging.getLogger(__name__)


def is_logged(method: str, path: str) -> bool:
    if method == "GET" and path.rstrip("/") == "/api/health":
        return False
    return path == "/api" or path.startswith("/api/") or INTEGRATION_PATH.match(path) is not None


def request_id_for(headers: Headers) -> str:
    """Return the caller's ``X-Request-Id``, or a new id when it is missing or not a plain id."""

    sent = headers.get(REQUEST_ID_HEADER, "")
    if _REQUEST_ID.fullmatch(sent) and not _KEY.search(sent):
        return sent
    return str(uuid.uuid4())


def _loggable_path(path: str) -> str:
    # Postgres text cannot hold NUL. Redact before cutting, so no part of a key is left.
    return _KEY.sub("ck_[redacted]", path.replace("\x00", ""))[:MAX_PATH_LENGTH]


def _integration_id(path: str, state: dict[str, Any]) -> uuid.UUID | None:
    created: uuid.UUID | None = state.get("integration_id")
    if created is not None:
        return created
    match = _INTEGRATION_ID.match(path)
    return uuid.UUID(match.group(1)) if match else None


def _save(call: ApiCall) -> None:
    try:
        with get_session_factory()() as session:
            session.add(call)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - a call must not fail because it was not logged
        logger.error("Could not write the API call log: %s", type(exc).__name__)


class CallLogMiddleware:
    """Outermost middleware, so it also sees calls that the other middleware refuses.

    It sets ``request.state.request_id``. A route that creates an integration sets
    ``request.state.integration_id``, because its path has no id yet.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_logged(scope["method"], scope["path"]):
            await self.app(scope, receive, send)
            return

        state: dict[str, Any] = scope.setdefault("state", {})
        state["request_id"] = request_id_for(Headers(scope=scope))
        path: str = scope["path"]
        called_at = datetime.now(timezone.utc)
        started = time.perf_counter()
        status = 500  # what the server answers when the app raises before a response starts

        async def send_and_note_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_and_note_status)
        finally:
            call = ApiCall(
                time=called_at,
                key_id=state.get("api_key_id"),
                integration_id=_integration_id(path, state),
                method=scope["method"][:MAX_METHOD_LENGTH],
                path=_loggable_path(path),
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000),
                request_id=state["request_id"],
            )
            await run_in_threadpool(_save, call)
