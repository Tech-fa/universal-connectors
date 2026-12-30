"""In-process Intuit sign-in and QuickBooks Online API used by tests. Localhost only.

It keeps the rules the connector depends on: refresh tokens that are replaced, pages by position,
inactive records that are left out, and at most 1,000 changes in one answer.
"""

from __future__ import annotations

import base64
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from conftest import free_port

SCOPE = "com.intuit.quickbooks.accounting"
LISTS = ("Customer", "Vendor", "Item", "Account")
QUERY = re.compile(
    r"SELECT \* FROM (?P<entity>\w+)(?: WHERE (?P<where>.+?))?(?: ORDERBY Id)?"
    r"(?: STARTPOSITION (?P<start>\d+))? MAXRESULTS (?P<size>\d+)"
)
API_PATH = re.compile(r"/(?P<environment>production|sandbox)/v3/company/(?P<company>\d+)/(?P<rest>.+)")


class FakeIntuit:
    """One company with an admin who can sign in."""

    def __init__(self) -> None:
        self.company = "4620816365012345678"
        self.environment = "production"
        self.client = ("", "")
        self.now = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
        self.records: dict[str, dict[str, dict[str, Any]]] = {}
        self.deleted: list[tuple[str, str, datetime]] = []
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.methods: list[str] = []
        self.authorize_queries: list[dict[str, str]] = []
        self.refresh_tokens_sent: list[str] = []
        self.revoked: list[dict[str, Any]] = []
        self.revoke_status = 200
        self.revoke_calls = 0
        self.access_tokens: set[str] = set()
        self.refresh_token = ""
        self.grant_ended = False
        self.refuse_client = False
        # Answers to give instead of the real one: (part of the path or query, status, body, headers), first match once.
        self.answers: list[tuple[str, int, Any, dict[str, str]]] = []
        self.before_answer: Any = None
        self._issued = 0
        self._lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    # The company

    def put(self, entity: str, record_id: str, **fields: Any) -> dict[str, Any]:
        """Create or change a record now."""

        with self._lock:
            stored = self.records.setdefault(entity, {})
            stamp = self.now.isoformat()
            raw = stored.get(record_id) or {"Id": record_id, "MetaData": {"CreateTime": stamp}}
            raw = {**raw, **fields, "MetaData": {**raw["MetaData"], "LastUpdatedTime": stamp}}
            if entity in LISTS:
                raw.setdefault("Active", True)
            stored[record_id] = raw
            return raw

    def put_quietly(self, entity: str, record_id: str, **fields: Any) -> None:
        """Change a record without a new LastUpdatedTime, like a balance that moves."""

        with self._lock:
            self.records[entity][record_id].update(fields)

    def delete(self, entity: str, record_id: str) -> None:
        with self._lock:
            del self.records[entity][record_id]
            self.deleted.append((entity, record_id, self.now))

    def answer(self, match: str, status: int, body: Any, headers: dict[str, str] | None = None, times: int = 1) -> None:
        self.answers += [(match, status, body, headers or {})] * times

    def fault(
        self, match: str, status: int, code: str, message: str = "Refused", kind: str = "ValidationFault", **more: Any
    ) -> None:
        body = {"Fault": {"Error": [{"Message": message, "Detail": message, "code": code}], "type": kind}}
        self.answer(match, status, body, **more)

    def expire_access_tokens(self) -> None:
        self.access_tokens.clear()

    def api_calls(self, text: str = "") -> list[str]:
        """The API calls made, as path and query, that hold this text."""

        listed = [f"{path}?{'&'.join(f'{key}={value}' for key, value in query.items())}" for _, path, query in self.calls]
        return [call for call in listed if text in call]

    # The API

    def respond(self, path: str, query: dict[str, str], token: str) -> tuple[int, Any, dict[str, str]]:
        if self.before_answer is not None:
            self.before_answer(path, query)
        text = f"{path}?{query.get('query', '')}{query.get('entities', '')}"
        for index, (match, status, body, headers) in enumerate(self.answers):
            if match in text:
                del self.answers[index]
                return status, body, headers
        matched = API_PATH.fullmatch(path)
        if matched is None:
            return 404, {}, {}
        if token not in self.access_tokens:
            return 401, _auth_fault("3200", "AuthenticationFailed", "AUTHENTICATION"), {}
        if (matched["company"], matched["environment"]) != (self.company, self.environment):
            return 403, _auth_fault("3100", "ApplicationAuthorizationFailed", "AUTHORIZATION"), {}
        assert query["minorversion"] == "75"
        rest = matched["rest"]
        if rest == f"companyinfo/{self.company}":
            return 200, self._stamped({"CompanyInfo": {"Id": "1", "CompanyName": "Larry's Bakery", "Country": "US"}}), {}
        if rest == "query":
            return 200, self._stamped({"QueryResponse": self._query(query["query"])}), {}
        if rest == "cdc":
            return 200, self._stamped({"CDCResponse": [{"QueryResponse": self._changes(query)}]}), {}
        entity, _slash, record_id = rest.partition("/")
        found = self.records.get(entity.capitalize(), {}).get(record_id)
        if found is None:
            error = {"Message": "Object Not Found", "Detail": f"Object {record_id} not found", "code": "610"}
            return 400, {"Fault": {"Error": [error], "type": "ValidationFault"}}, {}
        return 200, self._stamped({entity.capitalize(): found}), {}

    def _stamped(self, body: dict[str, Any]) -> dict[str, Any]:
        return {**body, "time": self.now.isoformat()}

    def _query(self, statement: str) -> dict[str, Any]:
        matched = QUERY.fullmatch(statement)
        assert matched is not None, statement
        entity = matched["entity"]
        where = matched["where"] or ""
        size = int(matched["size"])
        assert 1 <= size <= 1000
        rows = sorted(self.records.get(entity, {}).values(), key=lambda raw: int(raw["Id"]))
        if entity in LISTS:
            if "Active IN (true, false)" not in where:
                rows = [raw for raw in rows if raw["Active"]]
        else:
            assert "Active" not in where, "QuickBooks refuses this on a transaction"
        ids = re.search(r"Id IN \(([^)]*)\)", where)
        if ids is not None:
            wanted = {part.strip().strip("'") for part in ids[1].split(",")}
            rows = [raw for raw in rows if raw["Id"] in wanted]
        start = int(matched["start"] or 1)
        rows = rows[start - 1 : start - 1 + size]
        return {entity: rows, "startPosition": start, "maxResults": len(rows)} if rows else {}

    def _changes(self, query: dict[str, str]) -> list[dict[str, Any]]:
        since = datetime.fromisoformat(query["changedSince"])
        assert self.now - since <= timedelta(days=30), "QuickBooks refuses an older time"
        names = query["entities"].split(",")
        changed: list[tuple[str, dict[str, Any]]] = []
        for name in names:
            for raw in self.records.get(name, {}).values():
                if datetime.fromisoformat(raw["MetaData"]["LastUpdatedTime"]) >= since:
                    changed.append((name, raw))
        for name, record_id, moment in self.deleted:
            if name in names and moment >= since:
                gone = {"status": "Deleted", "Id": record_id, "MetaData": {"LastUpdatedTime": moment.isoformat()}}
                changed.append((name, gone))
        shown = changed[:1000]
        parts = []
        for name in names:
            rows = [raw for each, raw in shown if each == name]
            parts.append({name: rows, "startPosition": 1, "maxResults": len(rows)} if rows else {})
        return parts

    # Sign-in

    def token(self, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        self.client = (form.get("client_id", ""), form.get("client_secret", ""))
        if self.refuse_client:
            return 401, {"error": "invalid_client"}
        if form.get("grant_type") == "refresh_token":
            sent = form.get("refresh_token", "")
            self.refresh_tokens_sent.append(sent)
            if self.grant_ended or sent != self.refresh_token:
                return 400, {"error": "invalid_grant"}
        self._issued += 1
        access = f"qb-access-token-uc155-{self._issued}"
        self.refresh_token = f"qb-refresh-token-uc155-{self._issued}"
        self.access_tokens.add(access)
        return 200, {
            "access_token": access,
            "refresh_token": self.refresh_token,
            "token_type": "bearer",
            "expires_in": 3600,
            "x_refresh_token_expires_in": 8726400,
        }

    def revoke(self, body: bytes, authorization: str) -> int:
        self.revoke_calls += 1
        expected = base64.b64encode(":".join(self.client).encode()).decode()
        if authorization != f"Basic {expected}":
            return 401
        if json.loads(body)["token"] not in self.access_tokens:
            return 400
        if self.revoke_status == 200:
            self.revoked.append(json.loads(body))
            self.grant_ended = True
        return self.revoke_status

    def start(self) -> FakeIntuit:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
                with fake._lock:
                    if parsed.path == "/connect/oauth2":
                        fake.authorize_queries.append(query)
                        params = {"code": "code-1", "state": query["state"], "realmId": fake.company}
                        self.send_response(302)
                        self.send_header("Location", f"{query['redirect_uri']}?{urlencode(params)}")
                        self.end_headers()
                        return
                    fake.methods.append("GET")
                    fake.calls.append(("GET", parsed.path, query))
                    token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                    self._send(*fake.respond(parsed.path, query, token))

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                with fake._lock:
                    if self.path == "/oauth2/v1/tokens/bearer":
                        form = {key: values[0] for key, values in parse_qs(body.decode()).items()}
                        status, answer = fake.token(form)
                        self._send(status, answer, {})
                    elif self.path == "/v2/oauth2/tokens/revoke":
                        self._send(fake.revoke(body, self.headers.get("Authorization", "")), {}, {})
                    else:
                        fake.methods.append("POST")
                        self._send(200, {}, {})

            def _send(self, status: int, body: Any, headers: dict[str, str]) -> None:
                encoded = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(encoded)

        port = free_port()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.base_url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


def _auth_fault(code: str, message: str, kind: str) -> dict[str, Any]:
    """QuickBooks writes these with lower-case names."""

    return {"fault": {"error": [{"message": message, "detail": "", "code": code}], "type": kind}}
