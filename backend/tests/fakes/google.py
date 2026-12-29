"""In-process Google OAuth and Gmail endpoints used by tests. Localhost only."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from conftest import free_port
from fakes.google_calendar import FakeCalendar

GMAIL_PUSH_ACCOUNT = "gmail-api-push@system.gserviceaccount.com"


# Gmail refuses a larger JSON body. Larger messages use /upload.
MAX_JSON_BODY = 5 * 1024 * 1024


class FakeGoogle:
    """Authorize, token, tokeninfo, revoke, Gmail, and Pub/Sub for tests."""

    def __init__(self) -> None:
        self.email = "first.user@gmail.com"
        self.calendar = FakeCalendar()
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
        self.attachment_sizes: dict[tuple[str, str], int] = {}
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
        self.stop_failures = 0
        self.watch_error: dict[str, Any] | None = None
        self.watch_expiration_ms: int | None = None
        self.pubsub_messages: dict[str, list[dict[str, Any]]] = {}
        self.acked: list[str] = []
        self.pull_error: dict[str, Any] | None = None
        self.pull_hold_seconds = 0.0
        self.watched_topic = ""
        self.paths: list[str] = []
        self._ack_seq = 0
        self.send_count = 0
        self.upload_count = 0
        self.drafts: list[dict[str, Any]] = []
        self._id_seq = 0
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
                    provider.paths.append(parsed.path)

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
                if parsed.path.startswith("/calendar/"):
                    self._calendar(parsed.path, query)
                    return
                if parsed.path.startswith("/v1/"):
                    self._pubsub_get(parsed.path)
                    return
                self.send_error(404)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                with provider._lock:
                    provider.hosts.append(self.headers.get("Host", ""))
                    provider.paths.append(parsed.path)
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                if parsed.path.startswith("/v1/") and parsed.path.endswith((":pull", ":acknowledge")):
                    self._pubsub_post(parsed.path, raw_body.decode("utf-8"))
                    return
                if parsed.path == "/revoke":

                    self._json(200, {"ok": True})
                    return
                if parsed.path.startswith("/upload/gmail/"):
                    self._upload(parsed.path, raw_body)
                    return
                if parsed.path.startswith("/gmail/"):
                    self._gmail(parsed.path, body=raw_body)
                    return
                if parsed.path.startswith("/calendar/"):
                    self._calendar(parsed.path, {}, raw_body)
                    return
                if parsed.path != "/token":
                    self.send_error(404)
                    return
                body = raw_body.decode("utf-8")
                form = {key: values[0] for key, values in parse_qs(body).items()}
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

            def _calendar(self, path: str, query: dict[str, str], body: bytes = b"") -> None:
                token = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
                with provider._lock:
                    known = token in provider._tokens
                    status, payload, headers = provider.calendar.answer(self.command, path, query, body, known=known)
                self._json(status, payload, headers=headers)

            def do_PUT(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                with provider._lock:
                    provider.hosts.append(self.headers.get("Host", ""))
                    provider.paths.append(parsed.path)
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                if parsed.path.startswith("/upload/gmail/"):
                    self._upload(parsed.path, raw_body)
                    return
                if parsed.path.startswith("/gmail/"):
                    self._gmail(parsed.path, body=raw_body)
                    return
                self.send_error(404)

            def _upload(self, path: str, body: bytes) -> None:
                """Read a multipart/related upload: JSON first, then the message."""

                boundary = self.headers.get("Content-Type", "").split("boundary=", 1)[1].encode("ascii")
                _start, first, second, _end = body.split(b"--" + boundary)
                metadata = json.loads(first.split(b"\r\n\r\n", 1)[1])
                raw = second.split(b"\r\n\r\n", 1)[1].removesuffix(b"\r\n")
                target = metadata["message"] if "/drafts" in path else metadata
                target["raw"] = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
                with provider._lock:
                    provider.upload_count += 1
                self._gmail(path.removeprefix("/upload"), body=json.dumps(metadata).encode("utf-8"), uploaded=True)

            def do_PATCH(self) -> None:  # noqa: N802
                self.do_PUT()

            def do_DELETE(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                with provider._lock:
                    provider.hosts.append(self.headers.get("Host", ""))
                    provider.paths.append(parsed.path)
                if parsed.path.startswith("/gmail/"):
                    self._gmail(parsed.path)
                    return
                self.send_error(404)

            def _gmail(
                self,
                path: str,
                query: dict[str, str] | None = None,
                body: bytes | None = None,
                *,
                uploaded: bool = False,
            ) -> None:
                if body is not None and not uploaded and len(body) > MAX_JSON_BODY:
                    self._json(413, {"error": {"code": 413, "message": "Request Entity Too Large"}})
                    return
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
                    attachment_sizes = dict(provider.attachment_sizes)
                    history = list(provider.history)
                    history_too_old = provider.history_too_old
                    history_page_size = provider.history_page_size
                    fail_gets_after = provider.fail_gets_after
                    watch_error = provider.watch_error
                    watch_expiration_ms = provider.watch_expiration_ms
                    drafts = list(provider.drafts)
                    provider.gmail_calls.append(path)
                    if path == "/gmail/v1/users/me/watch":
                        provider.watch_calls += 1
                    if path == "/gmail/v1/users/me/stop":
                        provider.stop_calls += 1

                    retry_after = provider.retry_after
                    if (
                        path.startswith("/gmail/v1/users/me/messages/")
                        and path != "/gmail/v1/users/me/messages/send"
                        and not path.endswith(("/modify", "/trash", "/untrash"))
                    ):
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
                if path == "/gmail/v1/users/me/labels" and self.command == "GET":
                    self._json(200, {"labels": labels if labels is not None else _default_labels(mailbox)})
                    return
                if path.startswith("/gmail/v1/users/me/labels/") and self.command == "GET":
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
                if "/attachments/" in path and path.startswith("/gmail/v1/users/me/messages/"):
                    parts = path.strip("/").split("/")
                    # gmail / v1 / users / me / messages / {id} / attachments / {aid}
                    if len(parts) != 8:
                        self.send_error(404)
                        return
                    message_id, attachment_id = parts[5], parts[7]
                    found_message = None
                    if mailbox is not None:
                        found_message = next((item for item in mailbox if str(item.get("id")) == message_id), None)
                        if found_message is None:
                            self._json(404, {"error": {"code": 404, "message": "Requested entity was not found."}})
                            return
                    size = attachment_sizes.get((message_id, attachment_id))
                    if size is None:
                        size = _attachment_size(found_message, attachment_id)
                    if size is None:
                        self._json(404, {"error": {"code": 404, "message": "Attachment not found"}})
                        return
                    self._write_attachment(size)
                    return
                if (
                    path.startswith("/gmail/v1/users/me/messages/")
                    and path != "/gmail/v1/users/me/messages/send"
                    and "/attachments/" not in path
                    and not path.endswith(("/modify", "/trash", "/untrash"))
                    and self.command == "GET"
                ):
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
                    if str(params.get("format") or "") == "raw":
                        raw = base64.urlsafe_b64encode(_rfc822_bytes(found_message)).decode("ascii").rstrip("=")
                        self._json(
                            200,
                            {
                                "id": found_message.get("id"),
                                "threadId": found_message.get("threadId"),
                                "labelIds": found_message.get("labelIds") or [],
                                "raw": raw,
                            },
                        )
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
                payload = _json_body(body)
                if path == "/gmail/v1/users/me/messages/send":
                    stored = provider._store_raw(
                        str(payload.get("raw") or ""),
                        thread_id=str(payload.get("threadId") or "") or None,
                        labels=["SENT"],
                    )
                    with provider._lock:
                        provider.send_count += 1
                    self._json(200, {"id": stored["id"], "threadId": stored["threadId"], "labelIds": stored["labelIds"]})
                    return
                if path == "/gmail/v1/users/me/drafts" and self.command == "GET":
                    self._json(
                        200,
                        {
                            "drafts": [{"id": item["id"], "message": {"id": item["message"]["id"]}} for item in drafts],
                        },
                    )
                    return
                if path == "/gmail/v1/users/me/drafts" and self.command == "POST":
                    raw_message = payload.get("message")
                    message = raw_message if isinstance(raw_message, dict) else {}
                    stored = provider._store_raw(
                        str(message.get("raw") or ""),
                        thread_id=str(message.get("threadId") or "") or None,
                        labels=["DRAFT"],
                    )
                    draft = {"id": provider._next_id("r"), "message": stored}
                    with provider._lock:
                        provider.drafts.append(draft)
                    self._json(200, draft)
                    return
                if path == "/gmail/v1/users/me/drafts/send":
                    draft_id = str(payload.get("id") or "")
                    found = next((item for item in drafts if str(item.get("id")) == draft_id), None)
                    if found is None:
                        self._json(404, {"error": {"code": 404, "message": "Draft not found"}})
                        return
                    raw_found = found.get("message")
                    message = dict(raw_found) if isinstance(raw_found, dict) else {}
                    label_ids = [str(label) for label in (message.get("labelIds") or []) if str(label) != "DRAFT"]
                    if "SENT" not in label_ids:
                        label_ids.append("SENT")
                    message["labelIds"] = label_ids
                    draft_message_id = str(message.get("id"))
                    message["id"] = provider._next_id("m")  # Gmail gives the sent message a new id
                    with provider._lock:
                        provider.drafts = [item for item in provider.drafts if str(item.get("id")) != draft_id]
                        if provider.mailbox is None:
                            provider.mailbox = []
                        provider.mailbox = [
                            message if str(item.get("id")) == draft_message_id else item
                            for item in provider.mailbox
                        ]
                        provider.send_count += 1
                    self._json(200, {"id": message["id"], "threadId": message["threadId"], "labelIds": label_ids})
                    return
                if path.startswith("/gmail/v1/users/me/drafts/"):
                    draft_id = path.rsplit("/", 1)[-1]
                    found = next((item for item in drafts if str(item.get("id")) == draft_id), None)
                    if found is None:
                        self._json(404, {"error": {"code": 404, "message": "Draft not found"}})
                        return
                    if self.command == "GET":
                        self._json(200, found)
                        return
                    if self.command == "PUT":
                        raw_message = payload.get("message")
                        message = raw_message if isinstance(raw_message, dict) else {}
                        raw_found = found.get("message")
                        current_message = raw_found if isinstance(raw_found, dict) else {}
                        stored = provider._store_raw(
                            str(message.get("raw") or ""),
                            thread_id=str(message.get("threadId") or current_message.get("threadId") or "") or None,
                            labels=["DRAFT"],
                        )
                        updated = {"id": draft_id, "message": stored}
                        with provider._lock:
                            # Gmail replaces the message, so the draft message gets a new id.
                            provider.mailbox = [
                                item for item in provider.mailbox or [] if item.get("id") != current_message.get("id")
                            ]
                            provider.drafts = [
                                updated if str(item.get("id")) == draft_id else item for item in provider.drafts
                            ]
                        self._json(200, updated)
                        return
                    if self.command == "DELETE":
                        with provider._lock:
                            provider.drafts = [item for item in provider.drafts if str(item.get("id")) != draft_id]
                        self._json(200, {})
                        return
                if path.endswith("/modify") and path.startswith("/gmail/v1/users/me/messages/"):
                    message_id = path.strip("/").split("/")[5]
                    found_message = _find_message(mailbox, message_id)
                    if found_message is None:
                        self._json(404, {"error": {"code": 404, "message": "Requested entity was not found."}})
                        return
                    label_ids = [str(item) for item in (found_message.get("labelIds") or [])]
                    for label in payload.get("addLabelIds") or []:
                        if str(label) not in label_ids:
                            label_ids.append(str(label))
                    remove = {str(item) for item in (payload.get("removeLabelIds") or [])}
                    label_ids = [label for label in label_ids if label not in remove]
                    found_message["labelIds"] = label_ids
                    provider._replace_message(found_message)
                    self._json(200, {"id": message_id, "threadId": found_message.get("threadId"), "labelIds": label_ids})
                    return
                if path.endswith("/trash") and path.startswith("/gmail/v1/users/me/messages/"):
                    message_id = path.strip("/").split("/")[5]
                    found_message = _find_message(mailbox, message_id)
                    if found_message is None:
                        self._json(404, {"error": {"code": 404, "message": "Requested entity was not found."}})
                        return
                    label_ids = [str(item) for item in (found_message.get("labelIds") or []) if str(item) != "INBOX"]
                    if "TRASH" not in label_ids:
                        label_ids.append("TRASH")
                    found_message["labelIds"] = label_ids
                    provider._replace_message(found_message)
                    self._json(200, {"id": message_id, "threadId": found_message.get("threadId"), "labelIds": label_ids})
                    return
                if path.endswith("/untrash") and path.startswith("/gmail/v1/users/me/messages/"):
                    message_id = path.strip("/").split("/")[5]
                    found_message = _find_message(mailbox, message_id)
                    if found_message is None:
                        self._json(404, {"error": {"code": 404, "message": "Requested entity was not found."}})
                        return
                    label_ids = [str(item) for item in (found_message.get("labelIds") or []) if str(item) != "TRASH"]
                    if "INBOX" not in label_ids:
                        label_ids.append("INBOX")
                    found_message["labelIds"] = label_ids
                    provider._replace_message(found_message)
                    self._json(200, {"id": message_id, "threadId": found_message.get("threadId"), "labelIds": label_ids})
                    return
                if path == "/gmail/v1/users/me/labels" and self.command == "POST":
                    name = str(payload.get("name") or "")
                    label = {
                        "id": provider._next_id("Label"),
                        "name": name,
                        "type": "user",
                        "messagesTotal": 0,
                        "messagesUnread": 0,
                    }
                    with provider._lock:
                        if provider.labels is None:
                            provider.labels = _default_labels(mailbox)
                        provider.labels.append(label)
                    self._json(200, label)
                    return
                if path.startswith("/gmail/v1/users/me/labels/") and self.command in {"PUT", "PATCH"}:
                    label_id = path.rsplit("/", 1)[-1]
                    current = labels if labels is not None else _default_labels(mailbox)
                    found = next((item for item in current if item.get("id") == label_id), None)
                    if found is None:
                        self._json(404, {"error": {"code": 404, "message": "Label not found"}})
                        return
                    found = dict(found)
                    found["name"] = str(payload.get("name") or found.get("name") or "")
                    with provider._lock:
                        if provider.labels is None:
                            provider.labels = current
                        provider.labels = [
                            found if item.get("id") == label_id else item for item in (provider.labels or [])
                        ]
                    self._json(200, found)
                    return
                if path.startswith("/gmail/v1/users/me/labels/") and self.command == "DELETE":
                    label_id = path.rsplit("/", 1)[-1]
                    with provider._lock:
                        current = provider.labels if provider.labels is not None else _default_labels(mailbox)
                        provider.labels = [item for item in current if item.get("id") != label_id]
                    self._json(200, {})
                    return
                if path == "/gmail/v1/users/me/watch":
                    if watch_error is not None:
                        status = int(watch_error.get("status") or 400)
                        self._json(status, {"error": watch_error.get("error") or watch_error})
                        return
                    topic = str(payload.get("topicName") or "")
                    with provider._lock:
                        refused = provider.watched_topic not in {"", topic}
                        if not refused:
                            provider.watched_topic = topic
                    if refused:
                        self._json(400, {"error": {"code": 400, "message": "Only one user push notification client allowed"}})
                        return
                    expiration = watch_expiration_ms
                    if expiration is None:
                        expiration = 1_893_456_000_000
                    self._json(200, {"historyId": history_id, "expiration": str(expiration)})
                    return
                if path == "/gmail/v1/users/me/stop":
                    with provider._lock:
                        failing = provider.stop_failures > 0
                        if failing:
                            provider.stop_failures -= 1
                        else:
                            provider.watched_topic = ""
                    if failing:
                        self._json(500, {"error": {"code": 500, "message": "stop failed"}})
                        return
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
                    held_until = time.monotonic() + provider.pull_hold_seconds
                    while time.monotonic() < held_until and not provider.pubsub_messages.get(subscription):
                        time.sleep(0.02)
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

            def _write_attachment(self, size: int) -> None:
                prefix = f'{{"size":{size},"data":"'.encode("ascii")
                b64_len = 4 * ((size + 2) // 3)
                suffix = b'"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(prefix) + b64_len + len(suffix)))
                self.end_headers()
                self.wfile.write(prefix)
                written = 0
                chunk = 3 * 16_384
                while written < size:
                    take = min(chunk, size - written)
                    piece = bytes((written + offset) % 256 for offset in range(take))
                    encoded = base64.urlsafe_b64encode(piece)
                    written += take
                    if written < size:
                        encoded = encoded.rstrip(b"=")
                    self.wfile.write(encoded)
                self.wfile.write(suffix)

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

    def _next_id(self, prefix: str) -> str:
        with self._lock:
            self._id_seq += 1
            return f"{prefix}-{self._id_seq}"

    def _replace_message(self, message: dict[str, Any]) -> None:
        with self._lock:
            if self.mailbox is None:
                self.mailbox = [message]
                return
            replaced = False
            updated: list[dict[str, Any]] = []
            for item in self.mailbox:
                if str(item.get("id")) == str(message.get("id")):
                    updated.append(message)
                    replaced = True
                else:
                    updated.append(item)
            if not replaced:
                updated.append(message)
            self.mailbox = updated

    def _store_raw(
        self,
        raw: str,
        *,
        thread_id: str | None,
        labels: list[str],
        message_id: str | None = None,
    ) -> dict[str, Any]:
        stored = _message_from_raw(raw, message_id=message_id or self._next_id("m"), thread_id=thread_id, labels=labels)
        self._replace_message(stored)
        return stored


def _json_body(raw: bytes | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _find_message(mailbox: list[dict[str, Any]] | None, message_id: str) -> dict[str, Any] | None:
    if mailbox is None:
        return None
    found = next((item for item in mailbox if str(item.get("id")) == message_id), None)
    return dict(found) if isinstance(found, dict) else None


def _message_from_raw(
    raw: str,
    *,
    message_id: str,
    thread_id: str | None,
    labels: list[str],
) -> dict[str, Any]:
    from email import policy
    from email.parser import BytesParser

    try:
        padded = raw + "=" * (-len(raw) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")) if raw else b""
    except (ValueError, UnicodeEncodeError):
        decoded = b""
    parsed = BytesParser(policy=policy.default).parsebytes(decoded) if decoded else None
    headers: list[dict[str, str]] = []
    text = ""
    html = ""
    attachments: list[dict[str, Any]] = []
    if parsed is not None:
        for key, value in parsed.items():
            headers.append({"name": str(key), "value": str(value)})
        if parsed.is_multipart():
            for part in parsed.walk():
                disposition = str(part.get_content_disposition() or "")
                filename = part.get_filename()
                if filename or disposition == "attachment":
                    part_payload = part.get_payload(decode=True) or b""
                    attachments.append(
                        {
                            "filename": filename or "attachment",
                            "mime": part.get_content_type(),
                            "data": part_payload if isinstance(part_payload, bytes) else b"",
                        }
                    )
                    continue
                if part.get_content_type() == "text/plain" and not text:
                    content = part.get_content()
                    text = content if isinstance(content, str) else ""
                elif part.get_content_type() == "text/html" and not html:
                    content = part.get_content()
                    html = content if isinstance(content, str) else ""
        else:
            content = parsed.get_content()
            if parsed.get_content_type() == "text/html":
                html = content if isinstance(content, str) else ""
            else:
                text = content if isinstance(content, str) else decoded.decode("utf-8", errors="replace")
    if not headers:
        headers = [{"name": "Subject", "value": ""}]
        text = decoded.decode("utf-8", errors="replace")
    if not any(item["name"].lower() == "message-id" for item in headers):
        headers.append({"name": "Message-ID", "value": f"<{message_id}@fake.gmail>"})
    parts: list[dict[str, Any]] = []
    mime = "text/plain"
    payload_body: dict[str, Any] = {
        "size": len(text.encode("utf-8")),
        "data": base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("="),
    }
    if html or attachments:
        mime = "multipart/mixed" if attachments else "multipart/alternative"
        payload_body = {"size": 0}
        if text:
            parts.append(
                {
                    "partId": "0",
                    "mimeType": "text/plain",
                    "filename": "",
                    "headers": [{"name": "Content-Type", "value": "text/plain; charset=UTF-8"}],
                    "body": {
                        "size": len(text.encode("utf-8")),
                        "data": base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("="),
                    },
                }
            )
        if html:
            parts.append(
                {
                    "partId": "1",
                    "mimeType": "text/html",
                    "filename": "",
                    "headers": [{"name": "Content-Type", "value": "text/html; charset=UTF-8"}],
                    "body": {
                        "size": len(html.encode("utf-8")),
                        "data": base64.urlsafe_b64encode(html.encode("utf-8")).decode("ascii").rstrip("="),
                    },
                }
            )
        for index, item in enumerate(attachments):
            data = item["data"]
            parts.append(
                {
                    "partId": str(index + 2),
                    "mimeType": item["mime"],
                    "filename": item["filename"],
                    "headers": [{"name": "Content-Type", "value": item["mime"]}],
                    "body": {"attachmentId": f"att-{message_id}-{index}", "size": len(data)},
                }
            )
    mime_payload: dict[str, Any] = {
        "partId": "",
        "mimeType": mime,
        "filename": "",
        "headers": headers,
        "body": payload_body,
    }
    if parts:
        mime_payload["parts"] = parts
    chosen_thread = thread_id or f"thr-{message_id}"
    return {
        "id": message_id,
        "threadId": chosen_thread,
        "historyId": "5000",
        "labelIds": list(labels),
        "snippet": (text or html)[:40],
        "internalDate": "1767225600000",
        "sizeEstimate": len(decoded),
        "payload": mime_payload,
    }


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
    words = _free_text(query)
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
        if words and not _matches_text(message, words):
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


def _attachment_size(message: dict[str, Any] | None, attachment_id: str) -> int | None:
    if message is None:
        return 32 if attachment_id else None
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    for part in _walk_parts(payload if isinstance(payload, dict) else {}):
        raw_body = part.get("body")
        body = raw_body if isinstance(raw_body, dict) else {}
        if str(body.get("attachmentId") or "") == attachment_id:
            try:
                return int(body.get("size") or 32)
            except (TypeError, ValueError):
                return 32
    return None


def _walk_parts(part: dict[str, Any]) -> list[dict[str, Any]]:
    found = [part]
    for child in part.get("parts") or []:
        if isinstance(child, dict):
            found.extend(_walk_parts(child))
    return found


def _rfc822_bytes(message: dict[str, Any]) -> bytes:
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    headers = payload.get("headers") if isinstance(payload, dict) else []
    lines = []
    if isinstance(headers, list):
        for item in headers:
            if isinstance(item, dict) and item.get("name"):
                lines.append(f"{item['name']}: {item.get('value') or ''}")
    body = ""
    if isinstance(payload, dict):
        data = payload.get("body", {}).get("data") if isinstance(payload.get("body"), dict) else None
        if isinstance(data, str) and data:
            padded = data + "=" * (-len(data) % 4)
            body = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
        else:
            for part in payload.get("parts") or []:
                if isinstance(part, dict) and str(part.get("mimeType") or "") == "text/plain":
                    raw = part.get("body", {}).get("data") if isinstance(part.get("body"), dict) else None
                    if isinstance(raw, str) and raw:
                        padded = raw + "=" * (-len(raw) % 4)
                        body = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
                        break
    return ("\r\n".join(lines) + "\r\n\r\n" + body).encode("utf-8")


def _free_text(query: str) -> list[str]:
    words: list[str] = []
    for piece in query.replace("(", " ").replace(")", " ").split():
        if piece.upper() == "OR" or ":" in piece:
            continue
        words.append(piece.lower())
    return words


def _matches_text(message: dict[str, Any], words: list[str]) -> bool:
    hay = " ".join(
        [
            str(message.get("snippet") or ""),
            _header_value(message, "Subject"),
            _header_value(message, "From"),
            _header_value(message, "To"),
        ]
    ).lower()
    return all(word in hay for word in words)


def _header_value(message: dict[str, Any], name: str) -> str:
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    headers = payload.get("headers") if isinstance(payload, dict) else []
    if not isinstance(headers, list):
        return ""
    for item in headers:
        if isinstance(item, dict) and str(item.get("name") or "").lower() == name.lower():
            return str(item.get("value") or "")
    return ""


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

