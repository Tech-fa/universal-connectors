"""Parse a Gmail message payload into the stored gmail.message fields."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from typing import Any


def parse_message(raw: dict[str, Any]) -> dict[str, Any]:
    """Return every stored field for one Gmail messages.get payload."""

    payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
    headers = _headers(payload.get("headers") if isinstance(payload, dict) else None)
    text_body, html_body, attachments = _walk(payload if isinstance(payload, dict) else {})
    label_ids = [str(item) for item in (raw.get("labelIds") or []) if item]
    return {
        "id": str(raw.get("id") or ""),
        "threadId": str(raw.get("threadId") or ""),
        "historyId": str(raw.get("historyId") or ""),
        "labelIds": label_ids,
        "from": _header(headers, "From"),
        "to": _header(headers, "To"),
        "cc": _header(headers, "Cc"),
        "bcc": _header(headers, "Bcc"),
        "replyTo": _header(headers, "Reply-To"),
        "subject": _header(headers, "Subject"),
        "date": _message_date(headers, raw.get("internalDate")),
        "snippet": str(raw.get("snippet") or ""),
        "textBody": text_body,
        "htmlBody": html_body,
        "headers": headers,
        "size": _as_int(raw.get("sizeEstimate")),
        "isUnread": "UNREAD" in label_ids,
        "hasAttachments": bool(attachments),
        "attachments": attachments,
    }


def parse_label(raw: dict[str, Any]) -> dict[str, Any]:
    """Return the stored gmail.label fields."""

    return {
        "id": str(raw.get("id") or ""),
        "name": str(raw.get("name") or ""),
        "type": str(raw.get("type") or ""),
        "messageCount": _as_int(raw.get("messagesTotal")),
        "unreadCount": _as_int(raw.get("messagesUnread")),
    }


def thread_from_messages(thread_id: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a gmail.thread record from the messages that belong to it."""

    ordered = sorted(messages, key=lambda item: str(item.get("date") or ""))
    participants: list[str] = []
    seen: set[str] = set()
    for message in ordered:
        for field in ("from", "to", "cc", "bcc"):
            for part in _split_addresses(str(message.get(field) or "")):
                key = part.lower()
                if key not in seen:
                    seen.add(key)
                    participants.append(part)
    last = ordered[-1] if ordered else {}
    first = ordered[0] if ordered else {}
    return {
        "id": thread_id,
        "subject": str(first.get("subject") or last.get("subject") or ""),
        "participants": participants,
        "messageIds": [str(item.get("id") or "") for item in ordered if item.get("id")],
        "lastMessageDate": str(last.get("date") or ""),
    }


def _headers(raw: Any) -> dict[str, str]:
    headers: dict[str, str] = {}
    if not isinstance(raw, list):
        return headers
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        headers[name] = decode_header_value(str(item.get("value") or ""))
    return headers


def _header(headers: dict[str, str], name: str) -> str:
    if name in headers:
        return headers[name]
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return ""


def decode_header_value(value: str) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001 - a bad encoded header is kept as sent
        return value


def _message_date(headers: dict[str, str], internal_date: Any) -> str:
    raw = _header(headers, "Date")
    if raw:
        try:
            parsed = parsedate_to_datetime(raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        except (TypeError, ValueError, OverflowError):
            pass
    millis = _as_int(internal_date)
    if millis:
        return datetime.fromtimestamp(millis / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    return ""


def _walk(part: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    attachments: list[dict[str, Any]] = []
    bodies = {"text": "", "html": ""}
    _collect(part, attachments, bodies)
    return bodies["text"], bodies["html"], attachments


def _collect(part: dict[str, Any], attachments: list[dict[str, Any]], bodies: dict[str, str]) -> None:
    mime = str(part.get("mimeType") or "")
    filename = str(part.get("filename") or "")
    raw_body = part.get("body")
    body: dict[str, Any] = raw_body if isinstance(raw_body, dict) else {}
    headers = _headers(part.get("headers"))
    attachment_id = str(body.get("attachmentId") or "")
    if filename or attachment_id:
        attachments.append(
            {
                "id": attachment_id,
                "partId": str(part.get("partId") or ""),
                "filename": filename,
                "mimeType": mime,
                "size": _as_int(body.get("size")),
            }
        )
    else:
        data = body.get("data")
        if isinstance(data, str) and data:
            decoded = decode_body(data, _charset(headers, mime))
            if mime == "text/plain" and not bodies["text"]:
                bodies["text"] = decoded
            elif mime == "text/html" and not bodies["html"]:
                bodies["html"] = decoded
    for child in part.get("parts") or []:
        if isinstance(child, dict):
            _collect(child, attachments, bodies)


def decode_body(data: str, charset: str | None) -> str:
    raw = _b64url_decode(data)
    candidates = [charset, "utf-8", "latin-1"]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            return raw.decode(candidate)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _b64url_decode(data: str) -> bytes:
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return b""


def _charset(headers: dict[str, str], mime: str) -> str | None:
    content_type = _header(headers, "Content-Type") or mime
    for piece in content_type.split(";"):
        item = piece.strip()
        if item.lower().startswith("charset="):
            value = item.split("=", 1)[1].strip().strip('"').strip("'")
            return value or None
    return None


def _split_addresses(value: str) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
