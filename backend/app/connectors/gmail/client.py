"""One Gmail HTTP client: quota, priority, retries, and mapped errors.

Quota values follow Google's Gmail API quota page, checked 28 December 2026
(page last updated 12 December 2026): 6,000 units per user per minute;
messages.send 100, messages.get 20 (60 for full/raw/html), messages.list 5,
history.list 2, getProfile 1. The specification named 250 units per second
and messages.get 5; Google's current numbers are used instead.
"""

from __future__ import annotations

import base64
import json as json_lib
import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import httpx

from app.kit import oauth
from app.kit.context import get_vault_integration
from app.kit.errors import ApiError, RateLimitError
from app.kit.jobs import job_context

from .errors import (
    disconnected_error,
    is_invalid_grant,
    is_quota_error,
    is_scope_error,
    map_gmail_error,
    not_found_error,
    retry_after_seconds,
)

# Google, 12 December 2026: 6,000 quota units per minute per user per project.
QUOTA_UNITS_PER_USER = 6000
QUOTA_WINDOW_SECONDS = 60.0
SYNC_SHARE = 0.8
API_RETRIES = 3
BACKOFF_START_SECONDS = 1.0

# Per-method costs from the same Google page.
COST_GET_PROFILE = 1
COST_MESSAGES_LIST = 5
COST_HISTORY_LIST = 2
COST_MESSAGES_SEND = 100
COST_MESSAGES_GET_METADATA = 20
COST_MESSAGES_GET_FULL = 60
COST_MESSAGES_MODIFY = 5
COST_MESSAGES_TRASH = 5
COST_DRAFTS_LIST = 5
COST_DRAFTS_GET = 5
COST_DRAFTS_WRITE = 10
COST_DRAFTS_SEND = 100
COST_LABELS_LIST = 1
COST_WATCH = 100
COST_STOP = 50
COST_LABELS_WRITE = 5
COST_ATTACHMENTS_GET = 5

# Google takes about 5 MB in a JSON body. A larger message goes to the upload address.
MAX_JSON_RAW = 5_000_000
UPLOAD_TIMEOUT_SECONDS = 120.0

UNCLEAR_SEND_HINT = (
    "Check the Sent folder before you send again. This call is not retried, "
    "because the message may already have gone out."
)

Clock = Callable[[], float]
Sleeper = Callable[[float], None]


def messages_get_cost(fmt: str | None) -> int:
    if fmt in {None, "", "full", "raw", "html"}:
        return COST_MESSAGES_GET_FULL
    return COST_MESSAGES_GET_METADATA


class QuotaLimiter:
    """In-memory quota units per account. One app process owns the counts."""

    def __init__(
        self,
        *,
        limit: int = QUOTA_UNITS_PER_USER,
        window_seconds: float = QUOTA_WINDOW_SECONDS,
        sync_share: float = SYNC_SHARE,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
    ) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self.sync_share = sync_share
        self.clock = clock or time.monotonic
        self.sleeper = sleeper or time.sleep
        self._lock = threading.Lock()
        self._events: dict[str, deque[tuple[float, int, str]]] = defaultdict(deque)
        self._interactive_waiting: dict[str, int] = defaultdict(int)

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
            self._interactive_waiting.clear()
            self.clock = time.monotonic
            self.sleeper = time.sleep
            self.limit = QUOTA_UNITS_PER_USER
            self.window_seconds = QUOTA_WINDOW_SECONDS
            self.sync_share = SYNC_SHARE

    def acquire(self, account: str, units: int, *, interactive: bool) -> None:
        if units <= 0:
            return
        if interactive:
            with self._lock:
                self._interactive_waiting[account] += 1
        try:
            while True:
                wait_for = 0.0
                with self._lock:
                    now = self.clock()
                    self._prune(account, now)
                    used, sync_used = self._used(account)
                    allowed = self._can_take(used, sync_used, units, interactive, account)
                    if allowed:
                        self._events[account].append((now, units, "api" if interactive else "sync"))
                        return
                    wait_for = self._wait_seconds(
                        account,
                        now,
                        interactive=interactive,
                        used=used,
                        sync_used=sync_used,
                        units=units,
                    )
                self.sleeper(max(wait_for, 0.001))
        finally:
            if interactive:
                with self._lock:
                    self._interactive_waiting[account] = max(0, self._interactive_waiting[account] - 1)

    def snapshot(self, account: str) -> list[tuple[float, int, str]]:
        with self._lock:
            self._prune(account, self.clock())
            return list(self._events[account])

    def _can_take(
        self,
        used: int,
        sync_used: int,
        units: int,
        interactive: bool,
        account: str,
    ) -> bool:
        if used + units > self.limit:
            return False
        if interactive:
            return True
        if self._interactive_waiting[account] > 0:
            return False
        return sync_used + units <= int(self.limit * self.sync_share)

    def _used(self, account: str) -> tuple[int, int]:
        used = 0
        sync_used = 0
        for _stamp, units, kind in self._events[account]:
            used += units
            if kind == "sync":
                sync_used += units
        return used, sync_used

    def _prune(self, account: str, now: float) -> None:
        events = self._events[account]
        cutoff = now - self.window_seconds
        while events and events[0][0] <= cutoff:
            events.popleft()

    def _wait_seconds(
        self,
        account: str,
        now: float,
        *,
        interactive: bool,
        used: int,
        sync_used: int,
        units: int,
    ) -> float:
        # A sync held only so an interactive call can go first should resume as
        # soon as that call finishes, not after the rest of the quota window.
        if (
            not interactive
            and self._interactive_waiting[account] > 0
            and used + units <= self.limit
            and sync_used + units <= int(self.limit * self.sync_share)
        ):
            return 0.01
        events = self._events[account]
        if not events:
            return 0.01
        return max(0.001, events[0][0] + self.window_seconds - now)


_LIMITER = QuotaLimiter()


def limiter() -> QuotaLimiter:
    return _LIMITER


def reset_limiter() -> None:
    _LIMITER.reset()


def configure_limiter(
    *,
    clock: Clock | None = None,
    sleeper: Sleeper | None = None,
    limit: int | None = None,
    window_seconds: float | None = None,
) -> QuotaLimiter:
    if clock is not None:
        _LIMITER.clock = clock
    if sleeper is not None:
        _LIMITER.sleeper = sleeper
    if limit is not None:
        _LIMITER.limit = limit
    if window_seconds is not None:
        _LIMITER.window_seconds = window_seconds
    return _LIMITER


def _sync_running() -> bool:
    try:
        job_context()
    except RuntimeError:
        return False
    return True


class GmailClient:
    """Authorized Gmail calls for one account, through the shared quota limiter."""

    def __init__(
        self,
        *,
        account: str | None = None,
        interactive: bool | None = None,
        token: str | None = None,
        base_url: str | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.account = account or _account_key()
        self.interactive = (not _sync_running()) if interactive is None else interactive
        self._token = token
        self._base_url = base_url
        self._transport = transport
        self._timeout = timeout
        self._needed_scope = "gmail.readonly"

    def get_profile(self) -> dict[str, Any]:
        payload = self.request("GET", "/gmail/v1/users/me/profile", units=COST_GET_PROFILE)
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return a profile.")
        return payload

    def get_message(self, message_id: str, *, format: str = "full") -> dict[str, Any]:
        if not message_id:
            raise not_found_error(message_id)
        payload = self.request(
            "GET",
            f"/gmail/v1/users/me/messages/{message_id}",
            units=messages_get_cost(format),
            params={"format": format},
            message_id=message_id,
            missing_scope="gmail.readonly",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return a message.")
        return payload

    def list_messages(self, **params: Any) -> dict[str, Any]:
        payload = self.request(
            "GET",
            "/gmail/v1/users/me/messages",
            units=COST_MESSAGES_LIST,
            params=params or None,
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return a message list.")
        return payload

    def list_labels(self) -> dict[str, Any]:
        payload = self.request(
            "GET",
            "/gmail/v1/users/me/labels",
            units=COST_LABELS_LIST,
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return labels.")
        return payload

    def get_label(self, label_id: str) -> dict[str, Any]:
        payload = self.request(
            "GET",
            f"/gmail/v1/users/me/labels/{label_id}",
            units=COST_LABELS_LIST,
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return a label.")
        return payload

    def list_history(self, start_history_id: str, **params: Any) -> dict[str, Any]:
        query = {"startHistoryId": start_history_id, **params}
        payload = self.request(
            "GET",
            "/gmail/v1/users/me/history",
            units=COST_HISTORY_LIST,
            params=query,
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return history.")
        return payload

    def watch(self, topic_name: str) -> dict[str, Any]:
        payload = self.request(
            "POST",
            "/gmail/v1/users/me/watch",
            units=COST_WATCH,
            json={"topicName": topic_name},
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return a watch.")
        return payload

    def stop(self) -> dict[str, Any]:
        payload = self.request(
            "POST",
            "/gmail/v1/users/me/stop",
            units=COST_STOP,
            json={},
        )
        if not isinstance(payload, dict):
            return {}
        return payload

    def iter_attachment(self, message_id: str, attachment_id: str) -> Iterator[bytes]:
        """Yield decoded attachment bytes from Gmail without holding the file in memory."""

        if not message_id or not attachment_id:
            raise not_found_error(message_id)
        path = f"/gmail/v1/users/me/messages/{message_id}/attachments/{attachment_id}"
        retries = API_RETRIES
        refreshed = False
        attempt = 0
        while True:
            limiter().acquire(self.account, COST_ATTACHMENTS_GET, interactive=self.interactive)
            stream = self._open_stream("GET", path)
            try:
                if stream.status_code < 400:
                    yield from _iter_decoded_attachment(stream)
                    return
                stream.read()
                if stream.status_code == 401 and not refreshed:
                    refreshed = True
                    self._refresh_or_disconnect(stream)
                    continue
                if is_quota_error(stream) and attempt < retries:
                    delay = retry_after_seconds(stream, BACKOFF_START_SECONDS * (2**attempt))
                    limiter().sleeper(delay)
                    attempt += 1
                    continue
                try:
                    self._raise_mapped(
                        stream,
                        missing_scope=self._needed_scope,
                        message_id=message_id,
                        attempt=attempt,
                    )
                except ApiError as exc:
                    if exc.code == "not_found":
                        raise ApiError(
                            "not_found",
                            f"Gmail has no attachment {attachment_id} on message {message_id}.",
                            hint="Check the message id and the attachment id.",
                        ) from exc
                    raise
            finally:
                stream.close()

    def send_message(self, raw: str, *, thread_id: str | None = None) -> dict[str, Any]:
        payload = self._request_raw(
            "POST",
            "/gmail/v1/users/me/messages/send",
            raw,
            thread_id=thread_id,
            units=COST_MESSAGES_SEND,
            missing_scope="gmail.send",
            retry_unclear=False,
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the sent message.")
        return payload

    def list_drafts(self, **params: Any) -> dict[str, Any]:
        payload = self.request(
            "GET",
            "/gmail/v1/users/me/drafts",
            units=COST_DRAFTS_LIST,
            params=params or None,
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return a draft list.")
        return payload

    def get_draft(self, draft_id: str) -> dict[str, Any]:
        payload = self.request(
            "GET",
            f"/gmail/v1/users/me/drafts/{draft_id}",
            units=COST_DRAFTS_GET,
            params={"format": "full"},
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return a draft.")
        return payload

    def create_draft(self, raw: str, *, thread_id: str | None = None) -> dict[str, Any]:
        payload = self._request_raw(
            "POST",
            "/gmail/v1/users/me/drafts",
            raw,
            thread_id=thread_id,
            units=COST_DRAFTS_WRITE,
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the draft.")
        return payload

    def update_draft(self, draft_id: str, raw: str, *, thread_id: str | None = None) -> dict[str, Any]:
        payload = self._request_raw(
            "PUT",
            f"/gmail/v1/users/me/drafts/{draft_id}",
            raw,
            thread_id=thread_id,
            units=COST_DRAFTS_WRITE,
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the draft.")
        return payload

    def delete_draft(self, draft_id: str) -> None:
        self.request(
            "DELETE",
            f"/gmail/v1/users/me/drafts/{draft_id}",
            units=COST_DRAFTS_WRITE,
            missing_scope="gmail.modify",
        )

    def send_draft(self, draft_id: str) -> dict[str, Any]:
        payload = self.request(
            "POST",
            "/gmail/v1/users/me/drafts/send",
            units=COST_DRAFTS_SEND,
            json={"id": draft_id},
            missing_scope="gmail.send",
            retry_unclear=False,
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the sent message.")
        return payload

    def modify_message(
        self,
        message_id: str,
        *,
        add_label_ids: list[str] | None = None,
        remove_label_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        payload = self.request(
            "POST",
            f"/gmail/v1/users/me/messages/{message_id}/modify",
            units=COST_MESSAGES_MODIFY,
            json={
                "addLabelIds": list(add_label_ids or []),
                "removeLabelIds": list(remove_label_ids or []),
            },
            message_id=message_id,
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the modified message.")
        return payload

    def trash_message(self, message_id: str) -> dict[str, Any]:
        payload = self.request(
            "POST",
            f"/gmail/v1/users/me/messages/{message_id}/trash",
            units=COST_MESSAGES_TRASH,
            json={},
            message_id=message_id,
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the trashed message.")
        return payload

    def untrash_message(self, message_id: str) -> dict[str, Any]:
        payload = self.request(
            "POST",
            f"/gmail/v1/users/me/messages/{message_id}/untrash",
            units=COST_MESSAGES_TRASH,
            json={},
            message_id=message_id,
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the restored message.")
        return payload

    def create_label(self, name: str) -> dict[str, Any]:
        payload = self.request(
            "POST",
            "/gmail/v1/users/me/labels",
            units=COST_LABELS_WRITE,
            json={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"},
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the label.")
        return payload

    def update_label(self, label_id: str, name: str) -> dict[str, Any]:
        payload = self.request(
            "PATCH",  # PUT would also reset the label's visibility and colour
            f"/gmail/v1/users/me/labels/{label_id}",
            units=COST_LABELS_WRITE,
            json={"name": name},
            missing_scope="gmail.modify",
        )
        if not isinstance(payload, dict):
            raise ApiError("invalid_request", "Gmail did not return the label.")
        return payload

    def delete_label(self, label_id: str) -> None:
        self.request(
            "DELETE",
            f"/gmail/v1/users/me/labels/{label_id}",
            units=COST_LABELS_WRITE,
            missing_scope="gmail.modify",
        )

    def _request_raw(
        self,
        method: str,
        path: str,
        raw: str,
        *,
        thread_id: str | None,
        units: int,
        missing_scope: str,
        retry_unclear: bool = True,
    ) -> Any:
        """Send a base64url message: in the JSON body, or as an upload when it is large."""

        message: dict[str, Any] = {"threadId": thread_id} if thread_id else {}
        large = len(raw) > MAX_JSON_RAW
        if not large:
            message["raw"] = raw
        body = {"message": message} if "/drafts" in path else message
        if not large:
            return self.request(
                method, path, units=units, json=body, missing_scope=missing_scope, retry_unclear=retry_unclear
            )
        boundary = f"uc-{uuid.uuid4().hex}"
        content = b"".join(
            [
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("ascii"),
                json_lib.dumps(body).encode("utf-8"),
                f"\r\n--{boundary}\r\nContent-Type: message/rfc822\r\n\r\n".encode("ascii"),
                base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)),
                f"\r\n--{boundary}--\r\n".encode("ascii"),
            ]
        )
        return self.request(
            method,
            f"/upload{path}",
            units=units,
            params={"uploadType": "multipart"},
            content=content,
            content_type=f"multipart/related; boundary={boundary}",
            missing_scope=missing_scope,
            retry_unclear=retry_unclear,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        units: int,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        content: bytes | None = None,
        content_type: str | None = None,
        message_id: str | None = None,
        missing_scope: str | None = None,
        retry_unclear: bool = True,
    ) -> Any:
        scope = missing_scope or self._needed_scope
        retries = API_RETRIES
        last_response: httpx.Response | None = None
        refreshed = False
        attempt = 0
        while True:
            limiter().acquire(self.account, units, interactive=self.interactive)
            try:
                response = self._send(
                    method, path, params=params, json=json, content=content, content_type=content_type
                )
            except httpx.HTTPError as exc:
                if not retry_unclear:
                    raise unclear_send_error() from exc
                raise
            last_response = response
            if response.status_code < 400:
                return _json_body(response)
            if response.status_code == 401 and not refreshed:
                refreshed = True
                self._refresh_or_disconnect(response)
                continue
            # Before the quota check: a 5xx is unclear whatever reason it names.
            if not retry_unclear and response.status_code >= 500:
                raise unclear_send_error()
            if is_quota_error(response) and attempt < retries:
                delay = retry_after_seconds(response, BACKOFF_START_SECONDS * (2**attempt))
                limiter().sleeper(delay)
                attempt += 1
                continue
            self._raise_mapped(response, missing_scope=scope, message_id=message_id, attempt=attempt)
        assert last_response is not None

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None,
        json: dict[str, Any] | None,
        content: bytes | None = None,
        content_type: str | None = None,
    ) -> httpx.Response:
        url = f"{self._api_base().rstrip('/')}{path}"
        headers = {"Authorization": f"Bearer {self._access_token()}"}
        if content_type:
            headers["Content-Type"] = content_type
        timeout = self._timeout if content is None else max(self._timeout, UPLOAD_TIMEOUT_SECONDS)
        client_kwargs: dict[str, Any] = {"timeout": timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        with httpx.Client(**client_kwargs) as client:
            return client.request(method, url, headers=headers, params=params, json=json, content=content)

    def _open_stream(self, method: str, path: str) -> httpx.Response:
        url = f"{self._api_base().rstrip('/')}{path}"
        headers = {"Authorization": f"Bearer {self._access_token()}"}
        client_kwargs: dict[str, Any] = {"timeout": self._timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        client = httpx.Client(**client_kwargs)
        request = client.build_request(method, url, headers=headers)
        response = client.send(request, stream=True)
        original_close = response.close

        def close() -> None:
            original_close()
            client.close()

        response.close = close  # type: ignore[method-assign]
        return response

    def _api_base(self) -> str:
        if self._base_url:
            return self._base_url
        from app.connectors.gmail import GMAIL_API_BASE

        return GMAIL_API_BASE

    def _access_token(self) -> str:
        if self._token:
            return self._token
        return oauth.access_token()

    def _refresh_or_disconnect(self, response: httpx.Response) -> None:
        if is_scope_error(response):
            raise map_gmail_error(response, missing_scope=self._needed_scope)
        try:
            self._token = oauth.refresh()
        except Exception as exc:
            if getattr(exc, "code", None) == "integration_disconnected" or is_invalid_grant(response):
                raise disconnected_error() from exc
            raise

    def _raise_mapped(
        self,
        response: httpx.Response,
        *,
        missing_scope: str,
        message_id: str | None,
        attempt: int,
    ) -> None:
        delay = retry_after_seconds(response, BACKOFF_START_SECONDS * (2 ** max(attempt, 0)))
        if is_invalid_grant(response) or (
            response.status_code == 401 and not is_scope_error(response)
        ):
            self._mark_disconnected()
            raise disconnected_error()
        error = map_gmail_error(
            response,
            missing_scope=missing_scope,
            message_id=message_id,
            retry_after=delay,
        )
        if error.code == "rate_limited" and not self.interactive:
            raise RateLimitError(
                error.message,
                retry_at=datetime.now(timezone.utc) + timedelta(seconds=delay),
            )
        raise error

    def _mark_disconnected(self) -> None:
        try:
            oauth.refresh()
        except Exception:
            return


def _account_key() -> str:
    try:
        integration_id: UUID = get_vault_integration()
    except Exception:
        return "gmail"
    return str(integration_id)


def _json_body(response: httpx.Response) -> Any:
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        return {}


def _iter_decoded_attachment(response: httpx.Response) -> Iterator[bytes]:
    """Decode the Gmail attachment JSON `data` field as the body arrives."""

    window = bytearray()
    pending = ""
    in_data = False
    finished = False
    for chunk in response.iter_bytes(8192):
        if finished:
            continue
        data = chunk
        if not in_data:
            window.extend(chunk)
            marker = _data_value_start(window)
            if marker is None:
                if len(window) > 64:
                    del window[:-64]
                continue
            data = bytes(window[marker:])
            window.clear()
            in_data = True
        text = data.decode("ascii", errors="ignore")
        offset = 0
        while offset < len(text) and not finished:
            end = text.find('"', offset)
            piece = text[offset:] if end < 0 else text[offset:end]
            if end >= 0:
                finished = True
            offset = len(text) if end < 0 else end + 1
            cursor = 0
            while cursor < len(piece):
                pending += piece[cursor : cursor + 8192]
                cursor += 8192
                take = len(pending) - (len(pending) % 4)
                if take >= 4:
                    encoded, pending = pending[:take], pending[take:]
                    yield base64.urlsafe_b64decode(encoded)
    if pending:
        yield base64.urlsafe_b64decode(pending + "=" * (-len(pending) % 4))


def _data_value_start(window: bytearray) -> int | None:
    raw = bytes(window)
    key = raw.find(b'"data"')
    if key < 0:
        return None
    index = key + 6
    while index < len(raw) and raw[index] in b" \t\r\n":
        index += 1
    if index >= len(raw) or raw[index] != ord(":"):
        return None
    index += 1
    while index < len(raw) and raw[index] in b" \t\r\n":
        index += 1
    if index >= len(raw) or raw[index] != ord('"'):
        return None
    return index + 1


def unclear_send_error() -> ApiError:
    return ApiError(
        "conflict",
        "Gmail did not confirm whether the message was sent.",
        hint=UNCLEAR_SEND_HINT,
    )


def client(**kwargs: Any) -> GmailClient:
    return GmailClient(**kwargs)
