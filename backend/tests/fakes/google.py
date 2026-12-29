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
        self.history_id = "1000"
        self.mailbox: list[dict[str, Any]] | None = None
        self.labels: list[dict[str, Any]] | None = None
        self.history: list[dict[str, Any]] = []
        self.history_too_old = False
        self.history_page_size: int | None = None
        self.fail_gets_after: int | None = None
        self.get_count = 0
        self.gmail_error: dict[str, Any] | None = None
        self.message_error: dict[str, Any] | None = None
        self.refresh_invalid_grant = False
        self.retry_after = "2"
        self.pubsub_token = "pubsub-access-token-uc59"
        self.topics: dict[str, dict[str, Any]] = {}
        self.subscriptions: dict[str, dict[str, Any]] = {}
        self.topic_iam: dict[str, list[dict[str, Any]]] = {}
        self.gmail_calls: list[str] = []
        self.hosts: list[str] = []
        self.watch_calls = 0
        self.stop_calls = 0
        self.watch_error: dict[str, Any] | None = None
        self.watch_expiration_ms: int | None = None
        self.pubsub_messages: dict[str, list[dict[str, Any]]] = {}
        self.acked: list[str] = []
        self.pull_error: dict[str, Any] | None = None
        self._ack_seq = 0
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

    def publish(self, subscription: str, email: str, history_id: str) -> None:
        payload = json.dumps({"emailAddress": email, "historyId": history_id}).encode("utf-8")
        data = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        with self._lock:
            self._ack_seq += 1
            ack_id = f"ack-{self._ack_seq}"
            queue = self.pubsub_messages.setdefault(subscription, [])
            queue.append(
                {
                    "ackId": ack_id,
                    "message": {
                        "data": data,
                        "messageId": str(self._ack_seq),
                        "publishTime": "2026-12-28T12:00:00Z",
                    },
                }
            )

    def start(self) -> FakeGoogle:
        provider = self


        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                with provider._lock:
                    provider.hosts.append(self.headers.get("Host", ""))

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
                    self._gmail(parsed.path, query)
                    return
                if parsed.path.startswith("/v1/"):
                    self._pubsub_get(parsed.path)
                    return
                self.send_error(404)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                with provider._lock:
                    provider.hosts.append(self.headers.get("Host", ""))
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                form = {key: values[0] for key, values in parse_qs(body).items()}
                if parsed.path.startswith("/v1/") and (
                    parsed.path.endswith(":pull") or parsed.path.endswith(":acknowledge")
                ):
                    self._pubsub_post(parsed.path, body)
                    return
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

            def _gmail(self, path: str, query: dict[str, str] | None = None) -> None:
                header = self.headers.get("Authorization", "")
                token = header.removeprefix("Bearer ").strip()
                params = query or {}
                with provider._lock:
                    stored = provider._tokens.get(token)
                    email = provider.email
                    error = provider.gmail_error
                    message_error = provider.message_error
                    messages_total = provider.messages_total
                    history_id = provider.history_id
                    mailbox = None if provider.mailbox is None else list(provider.mailbox)
                    labels = None if provider.labels is None else list(provider.labels)
                    history = list(provider.history)
                    history_too_old = provider.history_too_old
                    history_page_size = provider.history_page_size
                    fail_gets_after = provider.fail_gets_after
                    watch_error = provider.watch_error
                    watch_expiration_ms = provider.watch_expiration_ms
                    provider.gmail_calls.append(path)
                    if path == "/gmail/v1/users/me/watch":
                        provider.watch_calls += 1
                    if path == "/gmail/v1/users/me/stop":
                        provider.stop_calls += 1

                    retry_after = provider.retry_after
                    if path.startswith("/gmail/v1/users/me/messages/") and path != "/gmail/v1/users/me/messages/send":
                        provider.get_count += 1
                        get_count = provider.get_count
                    else:
                        get_count = provider.get_count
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
                    total = len(mailbox) if mailbox is not None else messages_total
                    self._json(
                        200,
                        {
                            "emailAddress": stored.get("email") or email,
                            "messagesTotal": total,
                            "threadsTotal": 1,
                            "historyId": history_id,
                        },
                    )
                    return
                if path == "/gmail/v1/users/me/labels":
                    self._json(200, {"labels": labels if labels is not None else _default_labels(mailbox)})
                    return
                if path.startswith("/gmail/v1/users/me/labels/"):
                    label_id = path.rsplit("/", 1)[-1]
                    found = next(
                        (item for item in (labels if labels is not None else _default_labels(mailbox)) if item.get("id") == label_id),
                        None,
                    )
                    if found is None:
                        self._json(404, {"error": {"code": 404, "message": "Label not found"}})
                        return
                    self._json(200, found)
                    return
                if path.startswith("/gmail/v1/users/me/messages/") and path != "/gmail/v1/users/me/messages/send":
                    if message_error is not None:
                        status = int(message_error.get("status") or 404)
                        self._json(status, {"error": message_error.get("error") or message_error})
                        return
                    if fail_gets_after is not None and get_count > fail_gets_after:
                        self._json(500, {"error": {"code": 500, "message": "backendError"}})
                        return
                    message_id = path.rsplit("/", 1)[-1]
                    if mailbox is None:
                        self._json(200, {"id": message_id, "threadId": "t1"})
                        return
                    found_message = next((item for item in mailbox if str(item.get("id")) == message_id), None)
                    if found_message is None:
                        self._json(404, {"error": {"code": 404, "message": "Requested entity was not found."}})
                        return
                    self._json(200, found_message)
                    return
                if path == "/gmail/v1/users/me/messages":
                    if mailbox is None:
                        self._json(200, {"messages": [{"id": "m1"}], "resultSizeEstimate": 1})
                        return
                    chosen = _filter_mailbox(mailbox, params)
                    offset = int(params.get("pageToken") or 0)
                    size = int(params.get("maxResults") or 50)
                    page = chosen[offset : offset + size]
                    payload: dict[str, Any] = {
                        "messages": [{"id": item["id"], "threadId": item.get("threadId")} for item in page],
                        "resultSizeEstimate": len(chosen),
                    }
                    if offset + size < len(chosen):
                        payload["nextPageToken"] = str(offset + size)
                    self._json(200, payload)
                    return
                if path == "/gmail/v1/users/me/history":
                    if history_too_old:
                        self._json(404, {"error": {"code": 404, "message": "Requested entity was not found."}})
                        return
                    start = str(params.get("startHistoryId") or "0")
                    try:
                        start_id = int(start)
                    except ValueError:
                        start_id = 0
                    records = []
                    for item in history:
                        try:
                            item_id = int(str(item.get("id") or 0))
                        except ValueError:
                            continue
                        if item_id > start_id:
                            records.append(item)
                    size = history_page_size if history_page_size and history_page_size > 0 else max(len(records), 1)
                    try:
                        offset = int(params.get("pageToken") or 0)
                    except ValueError:
                        offset = 0
                    page = records[offset : offset + size]
                    history_payload: dict[str, Any] = {"historyId": history_id, "history": page}
                    if offset + size < len(records):
                        history_payload["nextPageToken"] = str(offset + size)
                    self._json(200, history_payload)
                    return
                if path == "/gmail/v1/users/me/messages/send":
                    self._json(200, {"id": "sent-1"})
                    return
                if path == "/gmail/v1/users/me/watch":
                    if watch_error is not None:
                        status = int(watch_error.get("status") or 400)
                        self._json(status, {"error": watch_error.get("error") or watch_error})
                        return
                    expiration = watch_expiration_ms
                    if expiration is None:
                        expiration = 1_893_456_000_000
                    self._json(200, {"historyId": history_id, "expiration": str(expiration)})
                    return
                if path == "/gmail/v1/users/me/stop":
                    self._json(200, {})
                    return
                self.send_error(404)

            def _pubsub_post(self, path: str, body: str) -> None:
                resource = path.removeprefix("/v1/")
                try:
                    payload = json.loads(body) if body else {}
                except ValueError:
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                if resource.endswith(":pull"):
                    subscription = resource[: -len(":pull")]
                    max_messages = int(payload.get("maxMessages") or 10)
                    with provider._lock:
                        pull_error = provider.pull_error
                        queue = list(provider.pubsub_messages.get(subscription) or [])
                        taken = queue[:max_messages]
                    if pull_error is not None:
                        status = int(pull_error.get("status") or 403)
                        self._json(status, {"error": pull_error.get("error") or pull_error})
                        return
                    self._json(200, {"receivedMessages": taken})
                    return
                if resource.endswith(":acknowledge"):
                    subscription = resource[: -len(":acknowledge")]
                    ack_ids = {str(item) for item in (payload.get("ackIds") or [])}
                    with provider._lock:
                        queue = list(provider.pubsub_messages.get(subscription) or [])
                        kept = [item for item in queue if str(item.get("ackId")) not in ack_ids]
                        provider.pubsub_messages[subscription] = kept
                        provider.acked.extend(sorted(ack_ids))
                    self._json(200, {})
                    return
                self._json(404, {"error": {"code": 404, "message": "Not found"}})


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


def _default_labels(mailbox: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    messages = mailbox or []
    labels: list[dict[str, Any]] = [
        {"id": "INBOX", "name": "INBOX", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
        {"id": "UNREAD", "name": "UNREAD", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
        {"id": "SPAM", "name": "SPAM", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
        {"id": "TRASH", "name": "TRASH", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
        {"id": "SENT", "name": "SENT", "type": "system", "messagesTotal": 0, "messagesUnread": 0},
    ]
    by_id: dict[str, dict[str, Any]] = {str(item["id"]): item for item in labels}
    for message in messages:
        unread = "UNREAD" in (message.get("labelIds") or [])
        for raw_label in message.get("labelIds") or []:
            label_id = str(raw_label)
            row = by_id.get(label_id)
            if row is None:
                row = {
                    "id": label_id,
                    "name": label_id,
                    "type": "user",
                    "messagesTotal": 0,
                    "messagesUnread": 0,
                }
                by_id[label_id] = row
                labels.append(row)
            row["messagesTotal"] = int(row.get("messagesTotal") or 0) + 1
            if unread:
                row["messagesUnread"] = int(row.get("messagesUnread") or 0) + 1
    if not messages:
        by_id["INBOX"]["messagesTotal"] = 1
    return labels


def _filter_mailbox(mailbox: list[dict[str, Any]], params: dict[str, str]) -> list[dict[str, Any]]:
    include_spam = str(params.get("includeSpamTrash") or "").lower() in {"true", "1", "yes"}
    label_id = params.get("labelIds")
    query = params.get("q") or ""
    after = _after_from_query(query)
    wanted_labels = _labels_from_query(query)
    chosen: list[dict[str, Any]] = []
    for message in mailbox:
        labels = {str(item) for item in (message.get("labelIds") or [])}
        if not include_spam and labels & {"SPAM", "TRASH"}:
            continue
        if label_id and label_id not in labels:
            continue
        if wanted_labels and labels.isdisjoint(wanted_labels):
            continue
        if after is not None:
            stamp = _message_day(message)
            if stamp is not None and stamp <= after:
                continue
        chosen.append(message)
    chosen.sort(key=lambda item: int(item.get("internalDate") or 0), reverse=True)
    return chosen


def _after_from_query(query: str) -> Any:
    from datetime import date

    for piece in query.replace("(", " ").replace(")", " ").split():
        if piece.startswith("after:"):
            raw = piece.split(":", 1)[1]
            parts = raw.split("/")
            if len(parts) == 3:
                try:
                    return date(int(parts[0]), int(parts[1]), int(parts[2]))
                except ValueError:
                    return None
    return None


def _labels_from_query(query: str) -> set[str]:
    found: set[str] = set()
    for piece in query.replace("(", " ").replace(")", " ").split():
        if piece.upper() == "OR":
            continue
        if piece.startswith("label:"):
            found.add(piece.split(":", 1)[1])
    return found


def _message_day(message: dict[str, Any]) -> Any:
    from datetime import datetime, timezone

    millis = message.get("internalDate")
    if millis is None:
        return None
    try:
        value = int(millis)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date()

