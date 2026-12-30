"""A webhook receiver used by tests. Listens on localhost only."""

from __future__ import annotations

import contextlib
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class FakeReceiver:
    """Keeps every message it accepted, and counts every call."""

    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        self.status = 200
        self.location = ""
        self.drip_seconds = 0.0  # the pause before each byte of the answer
        self.silent = False  # True takes the message and hangs up without an answer
        self.calls = 0
        self.messages: list[dict[str, Any]] = []
        self.hosts: list[str | None] = []
        self.requests: list[tuple[dict[str, str], bytes]] = []  # headers and raw body of every call
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.loads(raw)
                receiver.requests.append(({name.lower(): value for name, value in self.headers.items()}, raw))
                receiver.calls += 1
                receiver.hosts.append(self.headers["Host"])
                if receiver.status == 200:
                    receiver.messages.append(body)
                if receiver.silent:
                    self.close_connection = True
                    return
                if receiver.drip_seconds:
                    with contextlib.suppress(OSError):
                        for byte in b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n":
                            time.sleep(receiver.drip_seconds)
                            self.wfile.write(bytes([byte]))
                    return
                self.send_response(receiver.status)
                if receiver.location:
                    self.send_header("Location", receiver.location)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        if tls is not None:
            self._server.socket = tls.wrap_socket(self._server.socket, server_side=True)
        self.port: int = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/hook/made-up-token"

    @property
    def texts(self) -> list[str]:
        return [message["text"] for message in self.messages]

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
