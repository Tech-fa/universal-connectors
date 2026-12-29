"""Gmail read endpoints: stored mail, live reads, raw messages, and attachments."""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.datastructures import QueryParams

from app.kit import PageOf, PageParams, endpoint_docs, get_connector_integration, store
from app.kit.errors import ApiError

from .client import GmailClient
from .parse import parse_message
from .resources import LABEL, MESSAGE, RESOURCE_TYPES, THREAD

router = APIRouter()

STORE_FRESHNESS = (
    "Stored mail may be out of date until the next successful sync. Without Pub/Sub,"
    " incremental sync runs every polling interval (default 1 minute). With a healthy"
    " watch and a working pull subscription, a notification starts the sync and polling"
    " is an hourly catch-up. You can also start a sync with"
    " `POST /api/integrations/{id}/sync`. Profile, `live=true`, raw, attachments and"
    " search call Gmail and are current."
)
SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")

MessageId = Annotated[
    str,
    Path(description="The Gmail message id.", examples=["18f0a1"]),
]
ThreadId = Annotated[
    str,
    Path(description="The Gmail thread id.", examples=["18f0a0"]),
]
AttachmentId = Annotated[
    str,
    Path(description="The Gmail attachment id from the stored message.", examples=["att-1"]),
]


class ProfileOut(BaseModel):
    emailAddress: str = Field(description="The connected Gmail address.", examples=["ada@example.com"])
    messagesTotal: int = Field(description="How many messages Gmail reports.", examples=[42])
    threadsTotal: int = Field(description="How many threads Gmail reports.", examples=[17])
    historyId: str = Field(description="The mailbox history id.", examples=["12345"])


class AttachmentOut(BaseModel):
    id: str = Field(description="The Gmail attachment id.", examples=["att-1"])
    partId: str = Field(description="The MIME part id.", examples=["1"])
    filename: str = Field(description="The file name.", examples=["notes.pdf"])
    mimeType: str = Field(description="The MIME type Gmail stored.", examples=["application/pdf"])
    size: int = Field(description="The size in bytes.", examples=[1024])


class MessageOut(BaseModel):
    id: str = Field(description="The Gmail message id.", examples=["18f0a1"])
    threadId: str = Field(description="The thread this message belongs to.", examples=["18f0a0"])
    historyId: str = Field(description="The mailbox history id on this message.", examples=["12345"])
    labelIds: list[str] = Field(description="The labels on the message.", examples=[["INBOX", "UNREAD"]])
    from_: str = Field(alias="from", description="The From header.", examples=["Ada Lovelace <ada@example.com>"])
    to: str = Field(description="The To header.", examples=["alan@example.com"])
    cc: str = Field(description="The Cc header.", examples=[""])
    bcc: str = Field(description="The Bcc header.", examples=[""])
    replyTo: str = Field(description="The Reply-To header.", examples=[""])
    subject: str = Field(description="The decoded subject.", examples=["Notes"])
    date: str = Field(description="When the message was sent, ISO 8601.", examples=["2026-01-02T03:04:05Z"])
    snippet: str = Field(description="The short preview from Gmail.", examples=["See you then."])
    textBody: str = Field(description="The plain text body.", examples=["See you then."])
    htmlBody: str = Field(description="The HTML body.", examples=["<p>See you then.</p>"])
    headers: dict[str, str] = Field(
        description="Every header, with encoded values decoded.",
        examples=[{"From": "Ada Lovelace <ada@example.com>", "Subject": "Notes"}],
    )
    size: int = Field(description="The size Gmail estimates, in bytes.", examples=[2048])
    isUnread: bool = Field(description="True when the message has the UNREAD label.", examples=[True])
    hasAttachments: bool = Field(
        description="True when the message has at least one attachment.",
        examples=[False],
    )
    attachments: list[AttachmentOut] = Field(
        description="Attachment details. The files themselves are not stored.",
        examples=[[]],
    )

    model_config = {"populate_by_name": True}


class ThreadOut(BaseModel):
    id: str = Field(description="The Gmail thread id.", examples=["18f0a0"])
    subject: str = Field(description="The subject of the first message.", examples=["Notes"])
    participants: list[str] = Field(
        description="The addresses that appear on the thread.",
        examples=[["Ada Lovelace <ada@example.com>", "alan@example.com"]],
    )
    messageIds: list[str] = Field(description="The message ids in date order.", examples=[["18f0a1"]])
    lastMessageDate: str = Field(
        description="When the last message was sent, ISO 8601.",
        examples=["2026-01-02T03:04:05Z"],
    )


class ThreadDetailOut(ThreadOut):
    messages: list[MessageOut] = Field(
        description="The stored messages in this thread, oldest first.",
        examples=[[]],
    )


class LabelOut(BaseModel):
    id: str = Field(description="The Gmail label id.", examples=["INBOX"])
    name: str = Field(description="The label name.", examples=["INBOX"])
    type: str = Field(description="system or user.", examples=["system"])
    messageCount: int = Field(description="How many messages have this label.", examples=[12])
    unreadCount: int = Field(description="How many unread messages have this label.", examples=[3])


FromFilter = Annotated[
    str | None,
    Query(alias="from", description="Keep messages whose From header contains this text.", examples=["ada@example.com"]),
]
ToFilter = Annotated[
    str | None,
    Query(description="Keep messages whose To header contains this text.", examples=["alan@example.com"]),
]
SubjectFilter = Annotated[
    str | None,
    Query(description="Keep messages whose subject contains this text.", examples=["Notes"]),
]
LabelFilter = Annotated[
    str | None,
    Query(
        description="Keep messages with this label. The value may be the label id or the label name.",
        examples=["INBOX"],
    ),
]
UnreadFilter = Annotated[
    bool | None,
    Query(description="Keep unread messages when true, or read ones when false.", examples=[True]),
]
HasAttachmentFilter = Annotated[
    bool | None,
    Query(description="Keep messages that have an attachment when true.", examples=[True]),
]
ThreadFilter = Annotated[
    str | None,
    Query(description="Keep messages in this thread.", examples=["18f0a0"]),
]
AfterFilter = Annotated[
    str | None,
    Query(
        description="Keep messages sent at or after this ISO 8601 time, or on or after this date.",
        examples=["2026-01-02T00:00:00Z"],
    ),
]
BeforeFilter = Annotated[
    str | None,
    Query(
        description="Keep messages sent at or before this ISO 8601 time, or on or before this date.",
        examples=["2026-01-03T00:00:00Z"],
    ),
]
TextQuery = Annotated[
    str | None,
    Query(description="Search stored subject and text body with Postgres full-text search.", examples=["invoice"]),
]
LiveFlag = Annotated[
    bool,
    Query(description="When true, read the message from Gmail instead of the store.", examples=[False]),
]
SearchQuery = Annotated[
    str,
    Query(description="Gmail search syntax, sent to Gmail as `q`.", examples=["from:ada@example.com has:attachment"]),
]


def _resource(name: str) -> Any:
    for resource in RESOURCE_TYPES:
        if resource.name == name:
            return resource
    raise ApiError("not_found", f"Unknown resource {name}.")


def _page_data(page: Any) -> dict[str, Any]:
    return {"items": [item["data"] for item in page["items"]], "next_cursor": page["next_cursor"]}


def _as_datetime(raw: str, *, end_of_day: bool) -> str:
    text = raw.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        moment = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        if end_of_day:
            moment = moment + timedelta(days=1) - timedelta(microseconds=1)
        return moment.isoformat().replace("+00:00", "Z")
    return text


def _all_labels(integration_id: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = None
    while True:
        page = store.list_records(
            integration_id,
            "gmail",
            LABEL,
            store.RecordQuery(),
            _page(500, cursor),
        )
        items.extend(item["data"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            return items


def _page(limit: int, cursor: str | None) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(limit=limit, cursor=cursor)


def _resolve_label(integration_id: Any, value: str) -> str:
    wanted = value.strip()
    for label in _all_labels(integration_id):
        if str(label.get("id") or "") == wanted or str(label.get("name") or "") == wanted:
            return str(label.get("id") or wanted)
    lowered = wanted.lower()
    for label in _all_labels(integration_id):
        if str(label.get("name") or "").lower() == lowered:
            return str(label.get("id") or wanted)
    return wanted


def _message_query(request: Request, integration_id: Any) -> store.RecordQuery:
    mapped: list[tuple[str, str]] = []
    names = {
        "from": "from[contains]",
        "to": "to[contains]",
        "subject": "subject[contains]",
        "unread": "isUnread",
        "has_attachment": "hasAttachments",
        "thread_id": "threadId",
    }
    for key, value in request.query_params.multi_items():
        if key in {"limit", "cursor"}:
            continue
        if key == "label":
            mapped.append(("labelIds[contains]", _resolve_label(integration_id, value)))
            continue
        if key == "after":
            mapped.append(("date[gte]", _as_datetime(value, end_of_day=False)))
            continue
        if key == "before":
            mapped.append(("date[lte]", _as_datetime(value, end_of_day=True)))
            continue
        mapped.append((names.get(key, key), value))
    return store.parse_record_query(QueryParams(mapped), _resource(MESSAGE))


def _stored_message(integration_id: Any, message_id: str) -> dict[str, Any]:
    data = store.get_record(integration_id, "gmail", MESSAGE, message_id)["data"]
    if not isinstance(data, dict):
        raise ApiError("not_found", f"No stored message has id {message_id}.")
    return data


def _live_message(message_id: str) -> dict[str, Any]:
    return parse_message(GmailClient().get_message(message_id, format="full"))


def _rfc822(message_id: str) -> bytes:
    payload = GmailClient().get_message(message_id, format="raw")
    raw = payload.get("raw")
    if not isinstance(raw, str) or not raw:
        raise ApiError("not_found", f"Gmail has no raw message {message_id}.")
    padded = raw + "=" * (-len(raw) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise ApiError("invalid_request", "Gmail returned a raw message that could not be decoded.") from exc


def _attachment_meta(message: dict[str, Any], attachment_id: str) -> dict[str, Any]:
    for item in message.get("attachments") or []:
        if isinstance(item, dict) and str(item.get("id") or "") == attachment_id:
            return item
    return {"id": attachment_id, "filename": attachment_id, "mimeType": "application/octet-stream"}


def _filename(meta: dict[str, Any], attachment_id: str) -> str:
    raw = str(meta.get("filename") or attachment_id)
    cleaned = SAFE_FILENAME.sub("_", raw).strip("._") or attachment_id
    return cleaned


def _thread_messages(integration_id: Any, thread_id: str) -> list[dict[str, Any]]:
    query = store.RecordQuery(filters=(store.Filter("threadId", "eq", thread_id),), sort="date")
    items: list[dict[str, Any]] = []
    cursor = None
    while True:
        page = store.list_records(integration_id, "gmail", MESSAGE, query, _page(500, cursor))
        items.extend(item["data"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            return items


@router.get(
    "/profile",
    **endpoint_docs(
        summary="Read the Gmail profile",
        what="Returns the connected mailbox profile from Gmail: address, message count, thread count and history id.",
        when="Use it to confirm which account is connected. The answer is current because Gmail is called.",
        side_effects="None. It only reads Gmail.",
        errors={
            "rate_limited": "Gmail asked to wait after retries.",
            "integration_disconnected": "Gmail revoked access or rejected the grant.",
            "provider_scope_missing": "The connected account did not grant gmail.readonly.",
        },
        response=ProfileOut,
        response_example={
            "emailAddress": "ada@example.com",
            "messagesTotal": 42,
            "threadsTotal": 17,
            "historyId": "12345",
        },
    ),
)
def read_profile() -> dict[str, Any]:
    profile = GmailClient().get_profile()
    return {
        "emailAddress": str(profile.get("emailAddress") or ""),
        "messagesTotal": int(profile.get("messagesTotal") or 0),
        "threadsTotal": int(profile.get("threadsTotal") or 0),
        "historyId": str(profile.get("historyId") or ""),
    }


@router.get(
    "/messages",
    **endpoint_docs(
        summary="List stored Gmail messages",
        what="Returns stored messages, newest change first. Filter with `from`, `to`, `subject`, `label`,"
        " `unread`, `has_attachment`, `thread_id`, `after`, `before` and `q`. `label` accepts a label id or name.",
        when="Use it to find mail without calling Gmail. " + STORE_FRESHNESS,
        side_effects="None. It only reads what is stored here.",
        errors={
            "invalid_request": "A filter value is not allowed, a date has no time zone, or `q` is empty.",
            "invalid_limit": "limit is not from 1 to 500.",
            "invalid_cursor": "cursor is not one that this list returned.",
            "not_found": "The Gmail message resource is not available.",
        },
        response=PageOf[MessageOut],
    ),
)
def list_messages(
    request: Request,
    page: PageParams,
    from_: FromFilter = None,
    to: ToFilter = None,
    subject: SubjectFilter = None,
    label: LabelFilter = None,
    unread: UnreadFilter = None,
    has_attachment: HasAttachmentFilter = None,
    thread_id: ThreadFilter = None,
    after: AfterFilter = None,
    before: BeforeFilter = None,
    q: TextQuery = None,
) -> dict[str, Any]:
    del from_, to, subject, label, unread, has_attachment, thread_id, after, before, q
    integration = get_connector_integration(request)
    query = _message_query(request, integration.id)
    listed = store.list_records(integration.id, "gmail", MESSAGE, query, page)
    return _page_data(listed)


@router.get(
    "/messages/{message_id}",
    **endpoint_docs(
        summary="Read one Gmail message",
        what="Returns one stored message. `live=true` reads Gmail and returns the current parsed message.",
        when="Use the store by default. Send `live=true` when the stored copy may be out of date. " + STORE_FRESHNESS,
        side_effects="None. A live read calls Gmail and does not write the store.",
        errors={
            "not_found": "No stored message has this id, or Gmail has no such message on a live read.",
            "rate_limited": "Gmail asked to wait after retries.",
            "integration_disconnected": "Gmail revoked access or rejected the grant.",
            "provider_scope_missing": "The connected account did not grant gmail.readonly.",
        },
        response=MessageOut,
    ),
)
def read_message(
    request: Request,
    message_id: MessageId,
    live: LiveFlag = False,
) -> dict[str, Any]:
    if live:
        return _live_message(message_id)
    integration = get_connector_integration(request)
    return _stored_message(integration.id, message_id)


_RAW_DOCS = endpoint_docs(
    summary="Read a Gmail message as RFC 822",
    what="Returns the RFC 822 source of the message, fetched from Gmail.",
    when="Use it when you need the original MIME message. The answer is current because Gmail is called.",
    side_effects="None. It only reads Gmail.",
    errors={
        "not_found": "Gmail has no message with this id.",
        "invalid_request": "Gmail returned a raw message that could not be decoded.",
        "rate_limited": "Gmail asked to wait after retries.",
        "integration_disconnected": "Gmail revoked access or rejected the grant.",
        "provider_scope_missing": "The connected account did not grant gmail.readonly.",
    },
    response_example="From: ada@example.com\r\nSubject: Notes\r\n\r\nSee you then.",
)
_RAW_DOCS["responses"] = {
    200: {
        "description": "The RFC 822 message.",
        "content": {
            "message/rfc822": {
                "schema": {
                    "type": "string",
                    "description": "The RFC 822 source of the message.",
                    "examples": ["From: ada@example.com\r\nSubject: Notes\r\n\r\nSee you then."],
                },
                "examples": {
                    "example": {
                        "summary": "A full answer",
                        "value": "From: ada@example.com\r\nSubject: Notes\r\n\r\nSee you then.",
                    }
                },
            },
            "application/json": {
                "schema": {
                    "type": "string",
                    "description": "The RFC 822 source of the message.",
                    "examples": ["From: ada@example.com\r\nSubject: Notes\r\n\r\nSee you then."],
                },
                "examples": {
                    "example": {
                        "summary": "A full answer",
                        "value": "From: ada@example.com\r\nSubject: Notes\r\n\r\nSee you then.",
                    }
                },
            },
        },
    }
}


@router.get("/messages/{message_id}/raw", **_RAW_DOCS)
def read_raw(message_id: MessageId) -> Response:
    body = _rfc822(message_id)
    return Response(content=body, media_type="message/rfc822")


_ATTACHMENT_DOCS = endpoint_docs(
    summary="Download a Gmail attachment",
    what="Fetches the attachment from Gmail and streams it as a download. The file is not stored.",
    when="Use it to download a file named on a message. The answer is current because Gmail is called.",
    side_effects="None. The file is streamed and not kept.",
    errors={
        "not_found": "Gmail has no such message or attachment.",
        "rate_limited": "Gmail asked to wait after retries.",
        "integration_disconnected": "Gmail revoked access or rejected the grant.",
        "provider_scope_missing": "The connected account did not grant gmail.readonly.",
    },
    response_example="JVBERi0xLjQK",
)
_ATTACHMENT_DOCS["responses"] = {
    200: {
        "description": "The attachment bytes, sent as a download.",
        "content": {
            "application/octet-stream": {
                "schema": {
                    "type": "string",
                    "format": "binary",
                    "description": "The attachment file. It is always a download and is not rendered in the browser.",
                    "examples": ["JVBERi0xLjQK"],
                },
                "examples": {"example": {"summary": "A full answer", "value": "JVBERi0xLjQK"}},
            },
            "application/json": {
                "schema": {
                    "type": "string",
                    "format": "binary",
                    "description": "The attachment file. It is always a download and is not rendered in the browser.",
                    "examples": ["JVBERi0xLjQK"],
                },
                "examples": {"example": {"summary": "A full answer", "value": "JVBERi0xLjQK"}},
            },
        },
    }
}


@router.get("/messages/{message_id}/attachments/{attachment_id}", **_ATTACHMENT_DOCS)
def read_attachment(request: Request, message_id: MessageId, attachment_id: AttachmentId) -> StreamingResponse:
    integration = get_connector_integration(request)
    try:
        message = _stored_message(integration.id, message_id)
    except ApiError as exc:
        if exc.code != "not_found":
            raise
        message = {"attachments": []}
    meta = _attachment_meta(message, attachment_id)
    filename = _filename(meta, attachment_id)
    client = GmailClient()
    # Start the Gmail call before the download begins, so a missing file is 404
    # rather than a 200 that then drops the connection.
    iterator = client.iter_attachment(message_id, attachment_id)
    try:
        first = next(iterator)
    except StopIteration:
        first = b""

    def chunks() -> Iterator[bytes]:
        if first:
            yield first
        yield from iterator

    headers = {
        "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}",
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(chunks(), media_type="application/octet-stream", headers=headers)


@router.get(
    "/threads",
    **endpoint_docs(
        summary="List stored Gmail threads",
        what="Returns stored threads, newest change first.",
        when="Use it to list conversations without calling Gmail. " + STORE_FRESHNESS,
        side_effects="None. It only reads what is stored here.",
        errors={
            "invalid_limit": "limit is not from 1 to 500.",
            "invalid_cursor": "cursor is not one that this list returned.",
            "not_found": "The Gmail thread resource is not available.",
        },
        response=PageOf[ThreadOut],
    ),
)
def list_threads(request: Request, page: PageParams) -> dict[str, Any]:
    integration = get_connector_integration(request)
    listed = store.list_records(integration.id, "gmail", THREAD, store.RecordQuery(), page)
    return _page_data(listed)


@router.get(
    "/threads/{thread_id}",
    **endpoint_docs(
        summary="Read one Gmail thread",
        what="Returns one stored thread and the stored messages in it, oldest first.",
        when="Use it to open a conversation. " + STORE_FRESHNESS,
        side_effects="None. It only reads what is stored here.",
        errors={
            "not_found": "No stored thread has this id.",
            "invalid_cursor": "A stored-message page cursor was not valid.",
        },
        response=ThreadDetailOut,
    ),
)
def read_thread(request: Request, thread_id: ThreadId) -> dict[str, Any]:
    integration = get_connector_integration(request)
    thread = store.get_record(integration.id, "gmail", THREAD, thread_id)["data"]
    return {**thread, "messages": _thread_messages(integration.id, thread_id)}


@router.get(
    "/labels",
    **endpoint_docs(
        summary="List stored Gmail labels",
        what="Returns stored labels, newest change first.",
        when="Use it to see the mailbox labels. " + STORE_FRESHNESS,
        side_effects="None. It only reads what is stored here.",
        errors={
            "invalid_limit": "limit is not from 1 to 500.",
            "invalid_cursor": "cursor is not one that this list returned.",
            "not_found": "The Gmail label resource is not available.",
        },
        response=PageOf[LabelOut],
    ),
)
def list_labels(request: Request, page: PageParams) -> dict[str, Any]:
    integration = get_connector_integration(request)
    listed = store.list_records(integration.id, "gmail", LABEL, store.RecordQuery(), page)
    return _page_data(listed)


@router.get(
    "/search",
    **endpoint_docs(
        summary="Search Gmail",
        what="Searches the live mailbox with Gmail search syntax and returns the matching messages.",
        when="Use it when the store is not enough, or when you need Gmail operators such as `has:attachment`.",
        side_effects="None. It reads Gmail and does not write the store.",
        errors={
            "invalid_request": "`q` is missing or empty.",
            "invalid_limit": "limit is not from 1 to 500.",
            "rate_limited": "Gmail asked to wait after retries.",
            "integration_disconnected": "Gmail revoked access or rejected the grant.",
            "provider_scope_missing": "The connected account did not grant gmail.readonly.",
        },
        response=PageOf[MessageOut],
    ),
)
def search_messages(
    page: PageParams,
    q: SearchQuery,
) -> dict[str, Any]:
    if not q.strip():
        raise ApiError("invalid_request", "q must not be empty.")
    client = GmailClient()
    params: dict[str, Any] = {"q": q, "maxResults": page.limit}
    if page.cursor:
        params["pageToken"] = page.cursor
    listing = client.list_messages(**params)
    items = []
    for row in listing.get("messages") or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        items.append(parse_message(client.get_message(str(row["id"]), format="full")))
    next_cursor = listing.get("nextPageToken")
    return {"items": items, "next_cursor": str(next_cursor) if next_cursor else None}
