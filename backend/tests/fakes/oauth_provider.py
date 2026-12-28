"""In-process OAuth 2.0 provider used by tests. Listens on localhost only."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from conftest import free_port


class FakeOAuthProvider:
    """Authorize, token, and revoke endpoints with counters for tests."""

    def __init__(self) -> None:
        self.authorize_calls = 0
        self.token_calls = 0
        self.revoke_calls = 0
        self.stop_calls = 0
        self.token_grants: list[str] = []
        self.reject_refresh = False
        self.temporary_refresh_failures = 0
        self.expires_in = 3600
        self.access_token = "oauth-access-token-uc51-plain"
        self.refresh_token = "oauth-refresh-token-uc51-plain"
        self._codes: dict[str, dict[str, str]] = {}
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
    def stop_url(self) -> str:
        return f"{self.base_url}/stop"

    def start(self) -> FakeOAuthProvider:
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path != "/authorize":
                    self.send_error(404)
                    return
                query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
                with provider._lock:
                    provider.authorize_calls += 1
                    code = f"code-{provider.authorize_calls}"
                    provider._codes[code] = query
                redirect = query.get("redirect_uri", "")
                params = {"code": code, "state": query.get("state", "")}
                location = redirect + ("&" if "?" in redirect else "?") + urlencode(params)
                self.send_response(302)
                self.send_header("Location", location)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                form = {key: values[0] for key, values in parse_qs(body).items()}
                if parsed.path == "/revoke":
                    with provider._lock:
                        provider.revoke_calls += 1
                    self._json(200, {"ok": True})
                    return
                if parsed.path == "/stop":
                    with provider._lock:
                        provider.stop_calls += 1
                    self._json(200, {"ok": True})
                    return
                if parsed.path != "/token":
                    self.send_error(404)
                    return
                grant = form.get("grant_type", "")
                with provider._lock:
                    provider.token_calls += 1
                    provider.token_grants.append(grant)
                    if grant == "refresh_token" and provider.temporary_refresh_failures > 0:
                        provider.temporary_refresh_failures -= 1
                        self._json(503, {"error": "temporarily_unavailable"})
                        return
                    if grant == "refresh_token" and provider.reject_refresh:
                        self._json(400, {"error": "invalid_grant"})
                        return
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
                    elif grant == "refresh_token":
                        if form.get("refresh_token") != provider.refresh_token:
                            self._json(400, {"error": "invalid_grant"})
                            return
                    else:
                        self._json(400, {"error": "unsupported_grant_type"})
                        return
                    payload = {
                        "access_token": provider.access_token,
                        "refresh_token": provider.refresh_token,
                        "token_type": "Bearer",
                        "expires_in": provider.expires_in,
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
