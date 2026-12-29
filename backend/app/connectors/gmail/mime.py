"""Build RFC 822 messages for Gmail send, reply, forward and drafts."""

from __future__ import annotations

import base64
import html as html_lib
import re
from collections.abc import Iterable
from email.message import EmailMessage
from email.policy import SMTP, default
from email.utils import formataddr, getaddresses, parseaddr
from typing import Any

from app.kit.errors import ApiError

MAX_MESSAGE_BYTES = 25 * 1024 * 1024
BLOCKED_HEADERS = frozenset({"from", "bcc", "sender", "mime-version"})
# These have a field of their own. A second copy through `headers` is refused.
FIELD_HEADERS = frozenset({"to", "cc", "subject", "reply-to"})
HEADER_NAME = re.compile(r"^[!-9;-~]+$")
MIME_TYPE = re.compile(r"^([\w!#$&^.+-]+)/([\w!#$&^.+-]+)\s*(;.*)?$", re.ASCII)
CHARSET = re.compile(r";\s*charset=\"?([\w.:-]+)\"?", re.ASCII | re.IGNORECASE)
CONTENT_ID = re.compile(r"^<[^\s<>]+>$")
CONTENT_HEADER = re.compile(r"^content-", re.IGNORECASE)
# Everything Python or a mail server may read as the end of a line, and other control characters.
LINE_BREAK = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]")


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
        message["Reply-To"] = ", ".join(_addresses(reply_to, "reply_to"))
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
    text = _one_line(subject)
    if text.lower().startswith("re:"):
        return text
    return f"Re: {text}" if text else "Re:"


def forward_subject(subject: str) -> str:
    text = _one_line(subject)
    if text.lower().startswith("fwd:") or text.lower().startswith("fw:"):
        return text
    return f"Fwd: {text}" if text else "Fwd:"


def message_id_of(headers: dict[str, str]) -> str:
    return _one_line(_header(headers, "Message-ID"))


def references_for(headers: dict[str, str]) -> str:
    current = message_id_of(headers)
    previous = _header(headers, "References")
    parts = [part for part in previous.split() if part]
    if current and current not in parts:
        parts.append(current)
    return " ".join(parts)


def reply_recipients(headers: dict[str, str], connected: str) -> list[str]:
    """Return who a reply goes to: Reply-To, or From, or the first recipients of my own message."""

    if _sent_by(headers, connected):
        others = _without(_original_addresses(headers, "To"), {_mailbox(connected)})
        if others:
            return others
    return _original_addresses(headers, "Reply-To") or _original_addresses(headers, "From")


def reply_all_recipients(
    headers: dict[str, str],
    connected: str,
    extra_cc: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return To and Cc for reply-all, without the connected address or repeats."""

    sender: list[str] = []
    if not _sent_by(headers, connected):
        sender = _original_addresses(headers, "Reply-To") or _original_addresses(headers, "From")
    seen = {_mailbox(connected)}
    to = _without(sender + _original_addresses(headers, "To"), seen)
    cc = _without(_original_addresses(headers, "Cc") + _addresses(extra_cc, "cc"), seen)
    return to, cc


def _sent_by(headers: dict[str, str], connected: str) -> bool:
    mine = _mailbox(connected)
    return bool(mine) and any(_mailbox(item) == mine for item in _original_addresses(headers, "From"))


def _without(addresses: Iterable[str], seen: set[str]) -> list[str]:
    """Return the addresses that are not in `seen`, and add them to it."""

    kept: list[str] = []
    for address in addresses:
        key = _mailbox(address)
        if key and key not in seen:
            seen.add(key)
            kept.append(address)
    return kept


def _original_addresses(headers: dict[str, str], name: str) -> list[str]:
    """Read addresses from received mail. What cannot be mailed is left out, not refused.

    Other people wrote these headers, so they can hold groups such as
    `undisclosed-recipients:;`. Pass the header undecoded: a decoded name may hold a comma.
    """

    value = _one_line(_header(headers, name))
    if not value:
        return []
    try:
        parsed = [(item.display_name, item.addr_spec) for item in default.header_factory(name, value).addresses]
    except Exception:  # noqa: BLE001 - the parser raises many types on malformed mail
        parsed = getaddresses([value])
    found: list[str] = []
    for display_name, addr in parsed:
        try:
            found.append(_format_address(_one_line(display_name), addr, name))
        except ApiError:
            continue
    return found


def forward_html(intro_html: str | None, intro_text: str, body_html: str, body_text: str, headers: dict[str, str]) -> str:
    """Return the HTML of a forward: the new text, then the original message."""

    intro = intro_html or html_lib.escape(intro_text).replace("\n", "<br>")
    lines = "<br>".join(
        f"{name}: {html_lib.escape(_header(headers, name))}" for name in ("From", "Date", "Subject", "To")
    )
    original = body_html or f"<pre>{html_lib.escape(body_text)}</pre>"
    return f"<div>{intro}</div><br><div>---------- Forwarded message ----------<br>{lines}</div><br><div>{original}</div>"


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
    mime_type = str(item.get("mime_type") or "application/octet-stream").strip()
    matched = None if LINE_BREAK.search(mime_type) else MIME_TYPE.match(mime_type)
    if matched is None:
        raise ApiError("invalid_request", f"attachments.{index}.mime_type is not a MIME type.")
    maintype, subtype = matched.group(1).lower(), matched.group(2)
    if maintype in {"message", "multipart"}:  # these may not be base64 encoded
        maintype, subtype = "application", "octet-stream"
    data = item.get("data")
    if not isinstance(data, bytes):
        content = item.get("content")
        if not isinstance(content, str):
            raise ApiError("invalid_request", f"attachments.{index}.content must be base64.")
        try:
            data = base64.b64decode(content, validate=True)
        except (ValueError, TypeError) as exc:
            raise ApiError("invalid_request", f"attachments.{index}.content is not valid base64.") from exc
    options: dict[str, Any] = {}
    charset = CHARSET.search(mime_type)
    if charset and maintype == "text":
        options["params"] = {"charset": charset.group(1)}
    content_id = str(item.get("content_id") or "")
    if CONTENT_ID.match(content_id):  # keeps images inside a forwarded HTML body
        options["cid"] = content_id
    message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename, **options)


def _apply_headers(message: EmailMessage, headers: dict[str, str]) -> None:
    if not isinstance(headers, dict):
        raise ApiError("invalid_request", "headers must be an object of header names and values.")
    for raw_name, raw_value in headers.items():
        name = str(raw_name)
        if LINE_BREAK.search(name):
            raise ApiError("invalid_request", "A header name must not contain a line break.")
        name = name.strip()
        if not HEADER_NAME.match(name):
            raise ApiError(
                "invalid_request", "A header name must be printable ASCII without spaces or colons."
            )
        lowered = name.lower()
        if lowered in BLOCKED_HEADERS or lowered in FIELD_HEADERS or CONTENT_HEADER.match(name):
            raise ApiError(
                "invalid_request",
                f"The header {name} cannot be set.",
                hint="Leave out From, Bcc and Content headers. Use the to, cc, bcc, subject and reply_to fields.",
            )
        if name in message:
            raise ApiError("invalid_request", f"The header {name} is already set on this message.")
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
            found.append(_format_address(name, addr, field))
    return found


def _format_address(name: str, addr: str, field: str) -> str:
    local, _at, domain = addr.rpartition("@")
    if not local or not domain or re.search(r"\s", addr):
        raise ApiError("invalid_request", f"{field} is not a valid address.")
    if not local.isascii():
        raise ApiError(
            "invalid_request",
            f"{field} has an address with non-English letters before the @, which cannot be sent.",
            hint="Use an address with English letters before the @. The display name may use any language.",
        )
    try:
        ascii_domain = domain if domain.isascii() else domain.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ApiError("invalid_request", f"{field} is not a valid address.") from exc
    address = f"{local}@{ascii_domain}"
    return formataddr((name, address)) if name else address


def _one_line(value: str) -> str:
    """Put text from received mail on one line, so it can be used in a header."""

    return " ".join(LINE_BREAK.sub(" ", value).split())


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
