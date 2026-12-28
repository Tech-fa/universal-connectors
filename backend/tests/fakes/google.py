"""In-process Google OAuth and Gmail endpoints used by tests. Localhost only."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from conftest import free_port

GMAIL_PUSH_ACCOUNT = "gmail-api-push@system.gserviceaccount.com"


class FakeGoogle:
    """Authorize, token, tokeninfo, revoke, Gmail, and Pub/Sub for tests."""

    def __init__(self) -> None:
        self.email = "first.user@gmail.com"
        self.granted_scopes: str | None = None
        self.authorize_calls = 0
        self.token_calls = 0
        self.last_authorize_query: dict[str, str] = {}
        self.authorize_queries: list[dict[str, str]] = []
        self.access_token = "gmail-access-token-uc58-plain"
        self.refresh_token = "gmail-refresh-token-uc58-plain"
        self.expires_in = 3600
        self.messages_total = 1
        self.gmail_error: dict[str, Any] | None = None
        self.message_error: dict[str, Any] | None = None
        self.refresh_invalid_grant = False
        self.retry_after = "2"
        self.pubsub_token = "pubsub-access-token-uc59"
        self.topics: dict[str, dict[str, Any]] = {}
        self.subscriptions: dict[str, dict[str, Any]] = {}
        self.topic_iam: dict[str, list[dict[str, Any]]] = {}
        self.gmail_calls: list[str] = []
        self._token_seq = 0
        self._codes: dict[str, dict[str, str]] = {}
        self._tokens: dict[str, dict[str, str]] = {}
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    @property
    def authorize_url(self) -> str:
        return f"{self.base_url}/authorize"

    @property
    def token_url(self) -> str:
        return f"{self.base_url}/token"

    @property
    def revoke_url(self) -> str:
        return f"{self.base_url}/revoke"

    @property
    def tokeninfo_url(self) -> str:
        return f"{self.base_url}/tokeninfo"

    @property
    def api_base(self) -> str:
        return self.base_url

    def start(self) -> FakeGoogle:
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
                if parsed.path == "/authorize":
                    with provider._lock:
                        provider.authorize_calls += 1
                        provider.last_authorize_query = query
                        provider.authorize_queries.append(query)
                        code = f"code-{provider.authorize_calls}"
                        provider._codes[code] = query
                    redirect = query.get("redirect_uri", "")
                    params = {"code": code, "state": query.get("state", "")}
                    location = redirect + ("&" if "?" in redirect else "?") + urlencode(params)
                    self.send_response(302)
                    self.send_header("Location", location)
                    self.end_headers()
                    return
                if parsed.path == "/tokeninfo":
                    token = query.get("access_token", "")
                    with provider._lock:
                        stored = provider._tokens.get(token)
                        email = provider.email
                    if stored is None:
                        self._json(400, {"error": "invalid_token"})
                        return
                    self._json(
                        200,
                        {
                            "email": stored.get("email") or email,
                            "scope": stored.get("scope", ""),
                            "expires_in": provider.expires_in,
                        },
                    )
                    return
                if parsed.path.startswith("/gmail/"):
                    self._gmail(parsed.path)
                    return
                if parsed.path.startswith("/v1/"):
                    self._pubsub_get(parsed.path)
                    return
                self.send_error(404)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                form = {key: values[0] for key, values in parse_qs(body).items()}
                if parsed.path == "/revoke":
                    self._json(200, {"ok": True})
                    return
                if parsed.path.startswith("/gmail/"):
                    self._gmail(parsed.path)
                    return
                if parsed.path != "/token":
                    self.send_error(404)
                    return
                grant = form.get("grant_type", "")
                with provider._lock:
                    provider.token_calls += 1
                    if grant == "authorization_code":
                        stored = provider._codes.pop(form.get("code", ""), None)
                        if stored is None:
                            self._json(400, {"error": "invalid_grant"})
                            return
                        challenge = stored.get("code_challenge")
                        if challenge:
                            verifier = form.get("code_verifier", "")
                            digest = hashlib.sha256(verifier.encode("ascii")).digest()
                            expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
                            if expected != challenge:
                                self._json(400, {"error": "invalid_grant"})
                                return
                        scope = provider.granted_scopes
                        if scope is None:
                            scope = stored.get("scope", "")
                    elif grant == "refresh_token":
                        if provider.refresh_invalid_grant or form.get("refresh_token") != provider.refresh_token:
                            self._json(400, {"error": "invalid_grant"})
                            return
                        scope = provider.granted_scopes or ""
                    elif grant == "urn:ietf:params:oauth:grant-type:jwt-bearer":
                        issued = provider.pubsub_token
                        provider._tokens[issued] = {"scope": "pubsub", "email": "pubsub"}
                        self._json(
                            200,
                            {
                                "access_token": issued,
                                "token_type": "Bearer",
                                "expires_in": 3600,
                            },
                        )
                        return
                    else:
                        self._json(400, {"error": "unsupported_grant_type"})
                        return
                    provider._token_seq += 1
                    issued = f"{provider.access_token}-{provider._token_seq}"
                    provider._tokens[issued] = {
                        "scope": scope,
                        "email": provider.email,
                    }
                    payload = {
                        "access_token": issued,
                        "refresh_token": provider.refresh_token,
                        "token_type": "Bearer",
                        "expires_in": provider.expires_in,
                        "scope": scope,
                    }
                self._json(200, payload)

            def _gmail(self, path: str) -> None:
                header = self.headers.get("Authorization", "")
                token = header.removeprefix("Bearer ").strip()
                with provider._lock:
                    stored = provider._tokens.get(token)
                    email = provider.email
                    error = provider.gmail_error
                    message_error = provider.message_error
                    messages_total = provider.messages_total
                    provider.gmail_calls.append(path)
                    retry_after = provider.retry_after
                if stored is None:
                    self._json(401, {"error": {"code": 401, "message": "Invalid Credentials"}})
                    return
                if error is not None:
                    status = int(error.get("status") or 400)
                    headers = {}
                    if status == 429 and retry_after:
                        headers["Retry-After"] = str(retry_after)
                    self._json(status, {"error": error.get("error") or error}, headers=headers)
                    return
                if path == "/gmail/v1/users/me/profile":
                    self._json(
                        200,
                        {
                            "emailAddress": stored.get("email") or email,
                            "messagesTotal": messages_total,
                            "threadsTotal": 1,
                        },
                    )
                    return
                if path.startswith("/gmail/v1/users/me/messages/") and path != "/gmail/v1/users/me/messages/send":
                    if message_error is not None:
                        status = int(message_error.get("status") or 404)
                        self._json(status, {"error": message_error.get("error") or message_error})
                        return
                    message_id = path.rsplit("/", 1)[-1]
                    self._json(200, {"id": message_id, "threadId": "t1"})
                    return
                if path == "/gmail/v1/users/me/messages":
                    self._json(200, {"messages": [{"id": "m1"}], "resultSizeEstimate": 1})
                    return
                if path == "/gmail/v1/users/me/history":
                    self._json(200, {"historyId": "1", "history": []})
                    return
                if path == "/gmail/v1/users/me/messages/send":
                    self._json(200, {"id": "sent-1"})
                    return
                self.send_error(404)

            def _pubsub_get(self, path: str) -> None:
                resource = path.removeprefix("/v1/")
                with provider._lock:
                    topics = dict(provider.topics)
                    subscriptions = dict(provider.subscriptions)
                    topic_iam = {key: list(value) for key, value in provider.topic_iam.items()}
                if resource.endswith(":getIamPolicy"):
                    topic = resource[: -len(":getIamPolicy")]
                    if topic not in topics:
                        self._json(404, {"error": {"code": 404, "message": "Topic not found"}})
                        return
                    self._json(200, {"bindings": topic_iam.get(topic, [])})
                    return
                if resource in topics:
                    self._json(200, topics[resource])
                    return
                if resource in subscriptions:
                    self._json(200, subscriptions[resource])
                    return
                self._json(404, {"error": {"code": 404, "message": "Not found"}})

            def _json(
                self,
                status: int,
                payload: dict[str, Any],
                headers: dict[str, str] | None = None,
            ) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(raw)

        port = free_port()
        self.base_url = f"http://127.0.0.1:{port}"
        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._server = None
        self._thread = None
