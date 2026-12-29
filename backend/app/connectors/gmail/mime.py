"""Build RFC 822 messages for Gmail send, reply, forward and drafts."""

from __future__ import annotations

import base64
import re
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, getaddresses, parseaddr
from typing import Any

from app.kit.errors import ApiError

MAX_MESSAGE_BYTES = 25 * 1024 * 1024
BLOCKED_HEADERS = frozenset({"from", "bcc", "sender"})
CONTENT_HEADER = re.compile(r"^content-", re.IGNORECASE)
LINE_BREAK = re.compile(r"[\r\n]")


def encode_raw(raw: bytes) -> str:
    """Return the Gmail `raw` field: URL-safe base64 without padding."""

    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_raw(raw: str) -> bytes:
    padded = raw + "=" * (-len(raw) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise ApiError("invalid_request", "The raw message could not be decoded.") from exc


def build_message(
    *,
    to: list[str] | str | None = None,
    cc: list[str] | str | None = None,
    bcc: list[str] | str | None = None,
    subject: str = "",
    text: str | None = None,
    html: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    reply_to: str | None = None,
    headers: dict[str, str] | None = None,
    from_address: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> bytes:
    """Return one RFC 822 message. The finished bytes are at most 25 MB."""

    recipients_to = _addresses(to, "to")
    recipients_cc = _addresses(cc, "cc")
    recipients_bcc = _addresses(bcc, "bcc")
    if not recipients_to and not recipients_cc and not recipients_bcc:
        raise ApiError("invalid_request", "Send at least one address in to, cc or bcc.")

    message = EmailMessage(policy=SMTP)
    if from_address:
        message["From"] = _header_value(from_address, "From")
    if recipients_to:
        message["To"] = ", ".join(recipients_to)
    if recipients_cc:
        message["Cc"] = ", ".join(recipients_cc)
    if recipients_bcc:
        message["Bcc"] = ", ".join(recipients_bcc)
    message["Subject"] = _header_value(subject, "Subject")
    if reply_to:
        message["Reply-To"] = _header_value(reply_to, "Reply-To")
    if in_reply_to:
        message["In-Reply-To"] = _header_value(in_reply_to, "In-Reply-To")
    if references:
        message["References"] = _header_value(references, "References")
    _apply_headers(message, headers or {})

    plain = text if text is not None else ""
    rich = html if html is not None else ""
    if rich and plain:
        message.set_content(plain)
        message.add_alternative(rich, subtype="html")
    elif rich:
        message.set_content(rich, subtype="html")
    else:
        message.set_content(plain)

    for index, item in enumerate(attachments or []):
        _attach(message, item, index)

    raw = message.as_bytes()
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ApiError(
            "payload_too_large",
            "The finished message is larger than 25 MB.",
            hint="Send a smaller body or smaller attachments. The finished message must be at most 25 MB.",
        )
    return raw


def thread_id_for_reply(thread_id: str) -> str:
    """Replies, reply-all and forwards stay on the original thread."""

    return thread_id


def reply_subject(subject: str) -> str:
    text = subject.strip()
    if text.lower().startswith("re:"):
        return text
    return f"Re: {text}" if text else "Re:"


def forward_subject(subject: str) -> str:
    text = subject.strip()
    if text.lower().startswith("fwd:") or text.lower().startswith("fw:"):
        return text
    return f"Fwd: {text}" if text else "Fwd:"


def message_id_of(headers: dict[str, str]) -> str:
    return _header(headers, "Message-ID") or _header(headers, "Message-Id")


def references_for(headers: dict[str, str]) -> str:
    current = message_id_of(headers)
    previous = _header(headers, "References")
    parts = [part for part in previous.split() if part]
    if current and current not in parts:
        parts.append(current)
    return " ".join(parts)


def reply_recipient(headers: dict[str, str]) -> str:
    reply_to = _header(headers, "Reply-To")
    if reply_to:
        parsed = _addresses(reply_to, "Reply-To")
        if parsed:
            return parsed[0]
    sender = _header(headers, "From")
    parsed = _addresses(sender, "From")
    return parsed[0] if parsed else sender


def reply_all_recipients(
    headers: dict[str, str],
    connected: str,
) -> tuple[list[str], list[str]]:
    """Return To and Cc for reply-all, without the connected address or repeats."""

    mine = _mailbox(connected)
    sender = _addresses(_header(headers, "From"), "From")
    original_to = _addresses(_header(headers, "To"), "To")
    original_cc = _addresses(_header(headers, "Cc"), "Cc")
    seen: set[str] = set()
    if mine:
        seen.add(mine)

    to: list[str] = []
    cc: list[str] = []
    for address in sender + original_to:
        key = _mailbox(address)
        if not key or key in seen:
            continue
        seen.add(key)
        to.append(address)
    for address in original_cc:
        key = _mailbox(address)
        if not key or key in seen:
            continue
        seen.add(key)
        cc.append(address)
    if not to and original_to:
        for address in original_to:
            key = _mailbox(address)
            if key and key not in seen:
                seen.add(key)
                to.append(address)
    return to, cc


def forward_body(text: str, headers: dict[str, str]) -> str:
    lines = [
        "",
        "---------- Forwarded message ----------",
        f"From: {_header(headers, 'From')}",
        f"Date: {_header(headers, 'Date')}",
        f"Subject: {_header(headers, 'Subject')}",
        f"To: {_header(headers, 'To')}",
        "",
        text or "",
    ]
    return "\n".join(lines)


def _attach(message: EmailMessage, item: dict[str, Any], index: int) -> None:
    if not isinstance(item, dict):
        raise ApiError("invalid_request", f"attachments.{index} must be an object.")
    filename = _header_value(str(item.get("filename") or f"attachment-{index + 1}"), "filename")
    mime_type = str(item.get("mime_type") or item.get("mimeType") or "application/octet-stream")
    if "/" not in mime_type or LINE_BREAK.search(mime_type):
        raise ApiError("invalid_request", f"attachments.{index}.mime_type is not a MIME type.")
    content = item.get("content")
    if not isinstance(content, str) or not content:
        raise ApiError("invalid_request", f"attachments.{index}.content must be base64.")
    try:
        data = base64.b64decode(content, validate=True)
    except (ValueError, TypeError) as exc:
        raise ApiError("invalid_request", f"attachments.{index}.content is not valid base64.") from exc
    maintype, subtype = mime_type.split("/", 1)
    message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)


def _apply_headers(message: EmailMessage, headers: dict[str, str]) -> None:
    if not isinstance(headers, dict):
        raise ApiError("invalid_request", "headers must be an object of header names and values.")
    for raw_name, raw_value in headers.items():
        name = str(raw_name).strip()
        if not name:
            raise ApiError("invalid_request", "A header name must not be empty.")
        lowered = name.lower()
        if lowered in BLOCKED_HEADERS or lowered == "mime-version" or CONTENT_HEADER.match(name):
            raise ApiError(
                "invalid_request",
                f"The header {name} cannot be set.",
                hint="Leave out From, Bcc and Content headers. Set recipients with to, cc and bcc.",
            )
        if LINE_BREAK.search(name):
            raise ApiError("invalid_request", "A header name must not contain a line break.")
        message[name] = _header_value(str(raw_value), name)


def _addresses(value: list[str] | str | None, field: str) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list):
        items = [str(item) for item in value]
    else:
        raise ApiError("invalid_request", f"{field} must be a string or a list of addresses.")
    found: list[str] = []
    for item in items:
        text = _header_value(item, field)
        if not text:
            continue
        parsed = getaddresses([text])
        if not parsed:
            raise ApiError("invalid_request", f"{field} is not a valid address.")
        for name, addr in parsed:
            if not addr or "@" not in addr:
                raise ApiError("invalid_request", f"{field} is not a valid address.")
            found.append(formataddr((name, addr)) if name else addr)
    return found


def _header_value(value: str, field: str) -> str:
    if LINE_BREAK.search(value):
        raise ApiError(
            "invalid_request",
            f"{field} must not contain a line break.",
            hint="Send header values on one line.",
        )
    return value.strip() if field != "Subject" else value.replace("\t", " ").strip()


def _header(headers: dict[str, str], name: str) -> str:
    if name in headers:
        return headers[name]
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return ""


def mailbox_of(value: str) -> str:
    return _mailbox(value)


def _mailbox(value: str) -> str:
    _name, addr = parseaddr(value)
    return addr.strip().lower()
