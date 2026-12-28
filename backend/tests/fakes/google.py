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


class FakeGoogle:
    """Authorize, token, tokeninfo, revoke, and Gmail profile for tests."""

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
                if parsed.path == "/gmail/v1/users/me/profile":
                    header = self.headers.get("Authorization", "")
                    token = header.removeprefix("Bearer ").strip()
                    with provider._lock:
                        stored = provider._tokens.get(token)
                        email = provider.email
                    if stored is None:
                        self._json(401, {"error": {"code": 401, "message": "Invalid Credentials"}})
                        return
                    self._json(
                        200,
                        {
                            "emailAddress": stored.get("email") or email,
                            "messagesTotal": 1,
                            "threadsTotal": 1,
                        },
                    )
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
                        if form.get("refresh_token") != provider.refresh_token:
                            self._json(400, {"error": "invalid_grant"})
                            return
                        scope = provider.granted_scopes or ""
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

            def _json(self, status: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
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
