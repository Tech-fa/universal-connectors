"""Give every request an id and send it back as ``X-Request-Id``."""

from __future__ import annotations

import re
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api_keys.service import KEY_IN_TEXT
from app.errors import REQUEST_ID_HEADER
from app.logging import bind_request, clear_context, remember_header, set_integration_id

MAX_REQUEST_ID_LENGTH = 128

_REQUEST_ID = re.compile(rf"[A-Za-z0-9._:-]{{1,{MAX_REQUEST_ID_LENGTH}}}")
_INTEGRATION_ID = re.compile(
    r"^/(?:api/integrations|[^/]+-integration)/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:/|$)",
    re.IGNORECASE,
)
_SECRET_HEADERS = ("authorization", "x-api-key", "cookie")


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

        headers = Headers(scope=scope)
        request_id = request_id_for(headers)
        scope.setdefault("state", {})["request_id"] = request_id
        bind_request(request_id)
        for name in _SECRET_HEADERS:
            value = headers.get(name)
            if value:
                remember_header(name, value)
        match = _INTEGRATION_ID.match(scope.get("path", ""))
        if match:
            set_integration_id(match.group(1))

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            created = scope.get("state", {}).get("integration_id")
            if created is not None:
                set_integration_id(str(created))
            clear_context()
