"""Give every request an id and send it back as ``X-Request-Id``."""

from __future__ import annotations

import re
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api_keys.service import KEY_IN_TEXT
from app.errors import REQUEST_ID_HEADER

MAX_REQUEST_ID_LENGTH = 128

_REQUEST_ID = re.compile(rf"[A-Za-z0-9._:-]{{1,{MAX_REQUEST_ID_LENGTH}}}")


def request_id_for(headers: Headers) -> str:
    """Return the caller's ``X-Request-Id``, or a new id when it is missing or not a plain id."""

    sent = headers.get(REQUEST_ID_HEADER, "")
    if _REQUEST_ID.fullmatch(sent) and not KEY_IN_TEXT.search(sent):
        return sent
    return str(uuid.uuid4())


class RequestIdMiddleware:
    """Outermost middleware. It sets ``request.state.request_id`` for everything inside it."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = request_id_for(Headers(scope=scope))
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        await self.app(scope, receive, send_with_id)
