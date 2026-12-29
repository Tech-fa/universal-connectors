"""Gmail write endpoints: send, reply, drafts, labels, and mailbox changes."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, Field

from app.kit import (
    PageOf,
    PageParams,
    endpoint_docs,
    get_connector_integration,
    get_connector_settings,
    require_idempotency,
    store,
    vault,
)
from app.kit.errors import ApiError
from app.kit.vault import VaultError

from .client import GmailClient, unclear_send_error
from .mime import (
    MAX_MESSAGE_BYTES,
    build_message,
    decode_raw,
    encode_raw,
    forward_body,
    forward_html,
    forward_subject,
    message_id_of,
    references_for,
    reply_all_recipients,
    reply_recipients,
    reply_subject,
    thread_id_for_reply,
)
from .parse import parse_label, parse_message, thread_from_messages
from .resources import LABEL, MESSAGE, THREAD
from .routes_read import LabelOut, MessageOut

logger = logging.getLogger(__name__)
router = APIRouter()

WRITE_ERRORS = {
    "invalid_request": "A field is not allowed, a header has a line break, or Gmail refused the call.",
    "invalid_cursor": "A stored-message page cursor was not valid while the thread was updated.",
    "payload_too_large": "The finished message is larger than 25 MB.",
    "not_found": "Gmail has no such message, draft or label.",
    "conflict": "Gmail did not confirm a send. Check Sent before sending again.",
    "rate_limited": "Gmail asked to wait after retries.",
    "integration_disconnected": "Gmail revoked access or rejected the grant.",
    "provider_scope_missing": "The integration is read only, or Gmail did not grant gmail.modify or gmail.send.",
}

MessageId = Annotated[str, Path(description="The Gmail message id.", examples=["18f0a1"])]
DraftId = Annotated[str, Path(description="The Gmail draft id.", examples=["r-1"])]
LabelId = Annotated[str, Path(description="The Gmail label id.", examples=["Label_1"])]


class AttachmentIn(BaseModel):
    filename: str = Field(description="The file name.", examples=["notes.pdf"])
    mime_type: str = Field(
        default="application/octet-stream",
        description="The MIME type of the file.",
        examples=["application/pdf"],
    )
    content: str = Field(
        description="The file bytes as standard base64.",
        examples=["JVBERi0xLjQK"],
    )


class ComposeIn(BaseModel):
    to: list[str] = Field(default_factory=list, description="The To addresses.", examples=[["alan@example.com"]])
    cc: list[str] = Field(default_factory=list, description="The Cc addresses.", examples=[[]])
    bcc: list[str] = Field(default_factory=list, description="The Bcc addresses.", examples=[[]])
    subject: str = Field(default="", description="The subject.", examples=["Notes"])
    text: str | None = Field(default=None, description="The plain text body.", examples=["See you then."])
    html: str | None = Field(default=None, description="The HTML body.", examples=["<p>See you then.</p>"])
    attachments: list[AttachmentIn] = Field(
        default_factory=list,
        description="Files to attach. Each `content` is standard base64.",
        examples=[[]],
    )
    reply_to: str | None = Field(default=None, description="The Reply-To address.", examples=["ada@example.com"])
    headers: dict[str, str] = Field(
        default_factory=dict,
        description="Extra headers. From, Bcc and Content headers are refused, and values must not contain line breaks.",
        examples=[{"X-Campaign": "spring"}],
    )


class ReplyIn(BaseModel):
    text: str | None = Field(default=None, description="The plain text body.", examples=["Thanks."])
    html: str | None = Field(default=None, description="The HTML body.", examples=["<p>Thanks.</p>"])
    attachments: list[AttachmentIn] = Field(
        default_factory=list,
        description="Files to attach. Each `content` is standard base64.",
        examples=[[]],
    )
    cc: list[str] = Field(default_factory=list, description="Extra Cc addresses.", examples=[[]])
    bcc: list[str] = Field(default_factory=list, description="The Bcc addresses.", examples=[[]])
    headers: dict[str, str] = Field(
        default_factory=dict,
        description="Extra headers. From, Bcc and Content headers are refused.",
        examples=[{}],
    )


class ForwardIn(ComposeIn):
    pass


class ModifyIn(BaseModel):
    add_label_ids: list[str] = Field(
        default_factory=list,
        description="Label ids to add.",
        examples=[["STARRED"]],
    )
    remove_label_ids: list[str] = Field(
        default_factory=list,
        description="Label ids to remove.",
        examples=[["UNREAD"]],
    )


class LabelNameIn(BaseModel):
    name: str = Field(description="The label name.", examples=["Follow up"])


class DraftOut(BaseModel):
    id: str = Field(description="The Gmail draft id.", examples=["r-1"])
    message: MessageOut = Field(description="The draft message.")


class DeletedOut(BaseModel):
    id: str = Field(description="The id that was deleted.", examples=["r-1"])
    deleted: bool = Field(description="True when Gmail deleted it.", examples=[True])


def require_read_write(request: Request) -> None:
    settings = get_connector_settings(request)
    if str(settings.get("access") or "read_only") != "read_write":
        raise ApiError(
            "provider_scope_missing",
            "This Gmail integration is read only.",
            hint="Save the integration with read and write access, then connect again and grant gmail.modify and gmail.send.",
            details={"missing_scope": "gmail.send"},
        )


def _connected_email() -> str:
    try:
        email = vault.get("connected_email")
    except VaultError:
        email = ""
    return email if isinstance(email, str) else ""


def _compose_bytes(body: ComposeIn, **extra: Any) -> bytes:
    return build_message(
        to=body.to,
        cc=body.cc,
        bcc=body.bcc,
        subject=body.subject,
        text=body.text,
        html=body.html,
        attachments=[item.model_dump() for item in body.attachments],
        reply_to=body.reply_to,
        headers=body.headers,
        from_address=_connected_email() or None,
        **extra,
    )


def _store_message(integration_id: Any, message_id: str) -> dict[str, Any]:
    parsed = parse_message(GmailClient().get_message(message_id, format="full"))
    store.upsert(integration_id, MESSAGE, parsed["id"], parsed)
    thread_id = str(parsed.get("threadId") or "")
    if thread_id:
        _store_thread(integration_id, thread_id)
    return parsed


def _store_thread(integration_id: Any, thread_id: str) -> None:
    query = store.RecordQuery(filters=(store.Filter("threadId", "eq", thread_id),), sort="date")
    items: list[dict[str, Any]] = []
    cursor = None
    while True:
        page = store.list_records(
            integration_id,
            "gmail",
            MESSAGE,
            query,
            _page(500, cursor),
        )
        items.extend(item["data"] for item in page["items"] if isinstance(item.get("data"), dict))
        cursor = page["next_cursor"]
        if not cursor:
            break
    if items:
        store.upsert(integration_id, THREAD, thread_id, thread_from_messages(thread_id, items))
    else:
        store.soft_delete(integration_id, THREAD, thread_id)


def _forget_message(integration_id: Any, message: dict[str, Any]) -> None:
    """Drop a stored draft message that Gmail deleted or replaced."""

    if message.get("id"):
        store.soft_delete(integration_id, MESSAGE, str(message["id"]))
    if message.get("threadId"):
        _store_thread(integration_id, str(message["threadId"]))


def _page(limit: int, cursor: str | None) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(limit=limit, cursor=cursor)


def _store_label(integration_id: Any, raw: dict[str, Any]) -> dict[str, Any]:
    parsed = parse_label(raw)
    store.upsert(integration_id, LABEL, parsed["id"], parsed)
    return parsed


def _original(message_id: str) -> tuple[dict[str, Any], dict[str, str], dict[str, Any]]:
    """Return the parsed message, its headers as Gmail sent them, and its payload."""

    raw = GmailClient().get_message(message_id, format="full")
    payload = raw.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    headers = {
        str(item.get("name") or ""): str(item.get("value") or "")
        for item in payload.get("headers") or []
        if isinstance(item, dict)
    }
    return parse_message(raw), headers, payload


def _original_attachments(message_id: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Fetch the files of a message, so a forward carries them."""

    parts: list[dict[str, Any]] = []
    waiting = [payload]
    while waiting:
        part = waiting.pop(0)
        body = part.get("body") or {}
        if part.get("filename") or body.get("attachmentId"):
            parts.append(part)
            continue
        waiting = [child for child in part.get("parts") or [] if isinstance(child, dict)] + waiting
    if sum(int((part.get("body") or {}).get("size") or 0) for part in parts) > MAX_MESSAGE_BYTES:
        raise ApiError("payload_too_large", "The files on the original message are larger than 25 MB.")

    client = GmailClient()
    files: list[dict[str, Any]] = []
    for index, part in enumerate(parts):
        body = part.get("body") or {}
        if body.get("attachmentId"):
            data = b"".join(client.iter_attachment(message_id, str(body["attachmentId"])))
        else:
            data = decode_raw(str(body.get("data") or ""))
        content_id = next(
            (
                str(item.get("value") or "").strip()
                for item in part.get("headers") or []
                if isinstance(item, dict) and str(item.get("name") or "").lower() == "content-id"
            ),
            "",
        )
        files.append(
            {
                "filename": " ".join(str(part.get("filename") or f"attachment-{index + 1}").split()),
                "mime_type": str(part.get("mimeType") or "application/octet-stream"),
                "data": data,
                "content_id": content_id,
            }
        )
    return files


def _draft_out(raw: dict[str, Any]) -> dict[str, Any]:
    message = raw.get("message") if isinstance(raw.get("message"), dict) else {}
    parsed = parse_message(message if isinstance(message, dict) else {})
    return {"id": str(raw.get("id") or ""), "message": parsed}


def _known_message(raw: bytes) -> dict[str, Any]:
    """Read the message that was just built, for when Gmail cannot be asked for its copy."""

    built = BytesParser(policy=policy.default).parsebytes(raw)
    plain = built.get_body(("plain",))
    rich = built.get_body(("html",))
    files = [
        {
            "id": "",
            "partId": "",
            "filename": part.get_filename() or "",
            "mimeType": part.get_content_type(),
            "size": len(part.get_payload(decode=True) or b""),
        }
        for part in built.iter_attachments()
    ]
    known = parse_message(
        {"payload": {"headers": [{"name": name, "value": str(value)} for name, value in built.items()]}}
    )
    return {
        **known,
        "textBody": plain.get_content() if plain is not None else "",
        "htmlBody": rich.get_content() if rich is not None else "",
        "size": len(raw),
        "hasAttachments": bool(files),
        "attachments": files,
    }


def _with_ids(known: dict[str, Any], answer: dict[str, Any], labels: list[str]) -> dict[str, Any]:
    label_ids = [str(item) for item in answer.get("labelIds") or labels]
    return {
        **known,
        "id": str(answer.get("id") or ""),
        "threadId": str(answer.get("threadId") or known.get("threadId") or ""),
        "labelIds": label_ids,
        "isUnread": "UNREAD" in label_ids,
        "date": known.get("date") or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def _finish_send(integration_id: Any, sent: dict[str, Any], known: dict[str, Any]) -> dict[str, Any]:
    """Store and return a sent message. The email is out, so nothing here may fail the call.

    An error would tell the caller to send again, and a 500 also drops the Idempotency-Key.
    """

    if not sent.get("id"):
        raise unclear_send_error()
    try:
        return _store_message(integration_id, str(sent["id"]))
    except Exception:  # noqa: BLE001 - see above
        logger.exception("The email was sent, but Gmail's copy could not be read and stored.")
    message = _with_ids(known, sent, ["SENT"])
    try:
        store.upsert(integration_id, MESSAGE, message["id"], message)
        _store_thread(integration_id, message["threadId"])
    except Exception:  # noqa: BLE001 - see above
        logger.exception("The email was sent, but it could not be stored.")
    return message


def _send_raw(
    request: Request,
    raw: bytes,
    *,
    thread_id: str | None = None,
) -> dict[str, Any]:
    integration_id = get_connector_integration(request).id
    known = {**_known_message(raw), "threadId": thread_id or ""}
    sent = GmailClient().send_message(encode_raw(raw), thread_id=thread_id)
    return _finish_send(integration_id, sent, known)


@router.post(
    "/messages/send",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Send a Gmail message",
        what="This sends a real email. Builds a MIME message from the fields and sends it through Gmail."
        " The server sets the From address.",
        when="Use it to send a new message. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the message. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
        request_example={
            "to": ["alan@example.com"],
            "subject": "Notes",
            "text": "See you then.",
        },
    ),
)
def send_message(request: Request, body: ComposeIn) -> dict[str, Any]:
    return _send_raw(request, _compose_bytes(body))


@router.post(
    "/messages/{message_id}/reply",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Reply to a Gmail message",
        what="This sends a real email. Sends a reply in the same thread, with In-Reply-To and References set from the original.",
        when="Use it to answer the sender. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the reply. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
        request_example={"text": "Thanks."},
    ),
)
def reply_message(request: Request, message_id: MessageId, body: ReplyIn) -> dict[str, Any]:
    original, headers, _payload = _original(message_id)
    connected = _connected_email()
    raw = build_message(
        to=reply_recipients(headers, connected),
        cc=body.cc,
        bcc=body.bcc,
        subject=reply_subject(str(original.get("subject") or "")),
        text=body.text,
        html=body.html,
        attachments=[item.model_dump() for item in body.attachments],
        headers=body.headers,
        from_address=connected or None,
        in_reply_to=message_id_of(headers) or None,
        references=references_for(headers) or None,
    )
    return _send_raw(request, raw, thread_id=thread_id_for_reply(str(original.get("threadId") or "")) or None)


@router.post(
    "/messages/{message_id}/reply-all",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Reply to every recipient of a Gmail message",
        what="This sends a real email. Sends a reply-all in the same thread. The connected address and repeated addresses are left out.",
        when="Use it to answer everyone on the message. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the reply. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
        request_example={"text": "Thanks all."},
    ),
)
def reply_all_message(request: Request, message_id: MessageId, body: ReplyIn) -> dict[str, Any]:
    original, headers, _payload = _original(message_id)
    connected = _connected_email()
    to, cc = reply_all_recipients(headers, connected, body.cc)
    raw = build_message(
        to=to,
        cc=cc,
        bcc=body.bcc,
        subject=reply_subject(str(original.get("subject") or "")),
        text=body.text,
        html=body.html,
        attachments=[item.model_dump() for item in body.attachments],
        headers=body.headers,
        from_address=connected or None,
        in_reply_to=message_id_of(headers) or None,
        references=references_for(headers) or None,
    )
    return _send_raw(request, raw, thread_id=thread_id_for_reply(str(original.get("threadId") or "")) or None)


@router.post(
    "/messages/{message_id}/forward",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Forward a Gmail message",
        what="This sends a real email. Forwards the message in the same thread, with In-Reply-To and References set from the original."
        " `text` and `html` go above the original message. The files on the original are sent too.",
        when="Use it to pass a message on. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the forward. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
        request_example={"to": ["grace@example.com"], "text": "FYI"},
    ),
)
def forward_message(request: Request, message_id: MessageId, body: ForwardIn) -> dict[str, Any]:
    original, headers, payload = _original(message_id)
    shown = original["headers"]
    intro = body.text or ""
    original_text = str(original.get("textBody") or "")
    original_html = str(original.get("htmlBody") or "")
    html = None
    if body.html or original_html:
        html = forward_html(body.html, intro, original_html, original_text, shown)
    raw = build_message(
        to=body.to,
        cc=body.cc,
        bcc=body.bcc,
        subject=body.subject or forward_subject(str(original.get("subject") or "")),
        text=f"{intro}\n{forward_body(original_text, shown)}",
        html=html,
        attachments=[item.model_dump() for item in body.attachments] + _original_attachments(message_id, payload),
        reply_to=body.reply_to,
        headers=body.headers,
        from_address=_connected_email() or None,
        in_reply_to=message_id_of(headers) or None,
        references=references_for(headers) or None,
    )
    return _send_raw(request, raw, thread_id=thread_id_for_reply(str(original.get("threadId") or "")) or None)


@router.get(
    "/drafts",
    dependencies=[Depends(require_read_write)],
    **endpoint_docs(
        summary="List Gmail drafts",
        what="Lists drafts from Gmail.",
        when="Use it to see unsent drafts. The answer is current because Gmail is called.",
        side_effects="None. It only reads Gmail.",
        errors={
            "invalid_limit": "limit is not from 1 to 500.",
            "rate_limited": "Gmail asked to wait after retries.",
            "integration_disconnected": "Gmail revoked access or rejected the grant.",
            "provider_scope_missing": "The integration is read only, or Gmail did not grant gmail.modify.",
        },
        response=PageOf[DraftOut],
    ),
)
def list_drafts(page: PageParams) -> dict[str, Any]:
    client = GmailClient()
    params: dict[str, Any] = {"maxResults": page.limit}
    if page.cursor:
        params["pageToken"] = page.cursor
    listing = client.list_drafts(**params)
    items = []
    for row in listing.get("drafts") or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        items.append(_draft_out(client.get_draft(str(row["id"]))))
    next_cursor = listing.get("nextPageToken")
    return {"items": items, "next_cursor": str(next_cursor) if next_cursor else None}


@router.post(
    "/drafts",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Create a Gmail draft",
        what="Builds a MIME message and saves it as a Gmail draft.",
        when="Use it to keep a message without sending it. Send an `Idempotency-Key` so a retry does not create two drafts.",
        side_effects="Gmail stores the draft. The draft message is written to the store at once.",
        errors=WRITE_ERRORS,
        response=DraftOut,
        request_example={"to": ["alan@example.com"], "subject": "Notes", "text": "See you then."},
    ),
)
def create_draft(request: Request, body: ComposeIn) -> dict[str, Any]:
    integration_id = get_connector_integration(request).id
    raw = _compose_bytes(body)
    known = _known_message(raw)
    created = GmailClient().create_draft(encode_raw(raw))
    draft_id = str(created.get("id") or "")
    try:
        parsed = _draft_out(GmailClient().get_draft(draft_id))
    except Exception:  # noqa: BLE001 - the draft exists; an error here would make a retry create a second one
        logger.exception("The draft was created, but Gmail's copy could not be read.")
        answer = created.get("message")
        parsed = {"id": draft_id, "message": _with_ids(known, answer if isinstance(answer, dict) else {}, ["DRAFT"])}
    _store_draft(integration_id, parsed["message"])
    return parsed


def _store_draft(integration_id: Any, message: dict[str, Any]) -> None:
    if message.get("id"):
        store.upsert(integration_id, MESSAGE, str(message["id"]), message)
    if message.get("threadId"):
        _store_thread(integration_id, str(message["threadId"]))


@router.patch(
    "/drafts/{draft_id}",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Update a Gmail draft",
        what="Replaces the draft with a new MIME message built from the fields. A draft that answers a message"
        " stays in its thread. Gmail gives the draft message a new id; the draft id stays the same.",
        when="Use it to change an unsent draft. Send an `Idempotency-Key` so a retry does not apply twice.",
        side_effects="Gmail updates the draft. The stored message is written at once.",
        errors=WRITE_ERRORS,
        response=DraftOut,
        request_example={"to": ["alan@example.com"], "subject": "Notes", "text": "Updated."},
    ),
)
def update_draft(request: Request, draft_id: DraftId, body: ComposeIn) -> dict[str, Any]:
    client = GmailClient()
    current = client.get_draft(draft_id).get("message")
    before = parse_message(current if isinstance(current, dict) else {})
    chosen = {name.strip().lower() for name in body.headers}
    kept = {
        "in_reply_to": before["headers"].get("In-Reply-To") if "in-reply-to" not in chosen else None,
        "references": before["headers"].get("References") if "references" not in chosen else None,
    }
    client.update_draft(draft_id, encode_raw(_compose_bytes(body, **kept)), thread_id=before["threadId"] or None)
    parsed = _draft_out(client.get_draft(draft_id))
    message = parsed["message"]
    integration_id = get_connector_integration(request).id
    if message.get("id") != before["id"]:
        _forget_message(integration_id, before)
    _store_draft(integration_id, message)
    return parsed


@router.delete(
    "/drafts/{draft_id}",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Delete a Gmail draft",
        what="Deletes one draft. The message is not sent.",
        when="Use it to throw away an unsent draft. Send an `Idempotency-Key` so a retry is safe.",
        side_effects="Gmail deletes the draft. The stored draft message is marked deleted.",
        errors=WRITE_ERRORS,
        response=DeletedOut,
        response_example={"id": "r-1", "deleted": True},
    ),
)
def delete_draft(request: Request, draft_id: DraftId) -> dict[str, Any]:
    client = GmailClient()
    try:
        current = client.get_draft(draft_id)
    except ApiError as exc:
        if exc.code != "not_found":
            raise
        current = {}
    client.delete_draft(draft_id)
    raw_message = current.get("message")
    message = raw_message if isinstance(raw_message, dict) else {}
    _forget_message(get_connector_integration(request).id, message)
    return {"id": draft_id, "deleted": True}


@router.post(
    "/drafts/{draft_id}/send",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Send a Gmail draft",
        what="This sends a real email. Sends one draft. The draft is removed after Gmail accepts it.",
        when="Use it to send a draft that was saved earlier. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the message. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
    ),
)
def send_draft(request: Request, draft_id: DraftId) -> dict[str, Any]:
    integration_id = get_connector_integration(request).id
    client = GmailClient()
    draft = _draft_out(client.get_draft(draft_id))["message"]
    sent = client.send_draft(draft_id)
    message = _finish_send(integration_id, sent, draft)
    if draft["id"] != message["id"]:  # Gmail replaces the draft message with a new sent one
        try:
            _forget_message(integration_id, draft)
        except Exception:  # noqa: BLE001 - the email is out, so the call must not fail
            logger.exception("The draft was sent, but its stored draft message could not be removed.")
    return message


def _modify(
    request: Request,
    message_id: str,
    add: list[str],
    remove: list[str],
) -> dict[str, Any]:
    GmailClient().modify_message(message_id, add_label_ids=add, remove_label_ids=remove)
    integration = get_connector_integration(request)
    return _store_message(integration.id, message_id)


@router.post(
    "/messages/{message_id}/modify",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Add and remove labels on a Gmail message",
        what="Adds and removes labels on one message.",
        when="Use it to change labels. Send an `Idempotency-Key` so a retry is safe.",
        side_effects="Gmail updates the labels. The stored message is written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
        request_example={"add_label_ids": ["STARRED"], "remove_label_ids": ["UNREAD"]},
    ),
)
def modify_message(request: Request, message_id: MessageId, body: ModifyIn) -> dict[str, Any]:
    return _modify(request, message_id, body.add_label_ids, body.remove_label_ids)


def _shortcut_docs(summary: str, what: str) -> dict[str, Any]:
    return endpoint_docs(
        summary=summary,
        what=what,
        when="Use it as a shortcut for a common label change. Send an `Idempotency-Key` so a retry is safe.",
        side_effects="Gmail updates the labels. The stored message is written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
    )


@router.post(
    "/messages/{message_id}/mark-read",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **_shortcut_docs("Mark a Gmail message as read", "Removes the UNREAD label."),
)
def mark_read(request: Request, message_id: MessageId) -> dict[str, Any]:
    return _modify(request, message_id, [], ["UNREAD"])


@router.post(
    "/messages/{message_id}/mark-unread",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **_shortcut_docs("Mark a Gmail message as unread", "Adds the UNREAD label."),
)
def mark_unread(request: Request, message_id: MessageId) -> dict[str, Any]:
    return _modify(request, message_id, ["UNREAD"], [])


@router.post(
    "/messages/{message_id}/archive",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **_shortcut_docs("Archive a Gmail message", "Removes the INBOX label."),
)
def archive_message(request: Request, message_id: MessageId) -> dict[str, Any]:
    return _modify(request, message_id, [], ["INBOX"])


@router.post(
    "/messages/{message_id}/star",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **_shortcut_docs("Star a Gmail message", "Adds the STARRED label."),
)
def star_message(request: Request, message_id: MessageId) -> dict[str, Any]:
    return _modify(request, message_id, ["STARRED"], [])


@router.post(
    "/messages/{message_id}/unstar",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **_shortcut_docs("Remove the star from a Gmail message", "Removes the STARRED label."),
)
def unstar_message(request: Request, message_id: MessageId) -> dict[str, Any]:
    return _modify(request, message_id, [], ["STARRED"])


@router.post(
    "/messages/{message_id}/trash",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Move a Gmail message to trash",
        what="Moves one message to trash. The message is not deleted forever.",
        when="Use it to trash a message. Send an `Idempotency-Key` so a retry is safe.",
        side_effects="Gmail moves the message to trash. The stored message is written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
    ),
)
def trash_message(request: Request, message_id: MessageId) -> dict[str, Any]:
    GmailClient().trash_message(message_id)
    integration = get_connector_integration(request)
    return _store_message(integration.id, message_id)


@router.post(
    "/messages/{message_id}/untrash",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Restore a Gmail message from trash",
        what="Takes one message out of trash.",
        when="Use it to restore a trashed message. Send an `Idempotency-Key` so a retry is safe.",
        side_effects="Gmail restores the message. The stored message is written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
    ),
)
def untrash_message(request: Request, message_id: MessageId) -> dict[str, Any]:
    GmailClient().untrash_message(message_id)
    integration = get_connector_integration(request)
    return _store_message(integration.id, message_id)


@router.post(
    "/labels",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Create a Gmail label",
        what="Creates a user label.",
        when="Use it to add a label. Send an `Idempotency-Key` so a retry does not create two labels.",
        side_effects="Gmail creates the label. The stored label is written at once.",
        errors=WRITE_ERRORS,
        response=LabelOut,
        request_example={"name": "Follow up"},
    ),
)
def create_label(request: Request, body: LabelNameIn) -> dict[str, Any]:
    created = GmailClient().create_label(body.name)
    # A new label has no messages, so Gmail's answer is complete without its counts.
    integration = get_connector_integration(request)
    return _store_label(integration.id, created)


@router.patch(
    "/labels/{label_id}",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Rename a Gmail label",
        what="Changes the name of a user label.",
        when="Use it to rename a label. Send an `Idempotency-Key` so a retry is safe.",
        side_effects="Gmail renames the label. The stored label is written at once.",
        errors=WRITE_ERRORS,
        response=LabelOut,
        request_example={"name": "Waiting"},
    ),
)
def rename_label(request: Request, label_id: LabelId, body: LabelNameIn) -> dict[str, Any]:
    client = GmailClient()
    client.update_label(label_id, body.name)
    updated = client.get_label(label_id)  # the rename answer has no message counts
    integration = get_connector_integration(request)
    return _store_label(integration.id, updated)


@router.delete(
    "/labels/{label_id}",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Delete a Gmail label",
        what="Deletes a user label. Messages are not deleted.",
        when="Use it to remove a label. Send an `Idempotency-Key` so a retry is safe.",
        side_effects="Gmail deletes the label. The stored label is marked deleted.",
        errors=WRITE_ERRORS,
        response=DeletedOut,
        response_example={"id": "Label_1", "deleted": True},
    ),
)
def delete_label(request: Request, label_id: LabelId) -> dict[str, Any]:
    GmailClient().delete_label(label_id)
    integration = get_connector_integration(request)
    store.soft_delete(integration.id, LABEL, label_id)
    return {"id": label_id, "deleted": True}
