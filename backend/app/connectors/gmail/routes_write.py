"""Gmail write endpoints: send, reply, drafts, labels, and mailbox changes."""

from __future__ import annotations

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

from .client import GmailClient
from .mime import (
    build_message,
    encode_raw,
    forward_body,
    forward_subject,
    message_id_of,
    references_for,
    reply_all_recipients,
    reply_recipient,
    reply_subject,
    thread_id_for_reply,
)
from .parse import parse_label, parse_message, thread_from_messages
from .resources import LABEL, MESSAGE, THREAD
from .routes_read import LabelOut, MessageOut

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
    store.upsert(integration_id, THREAD, thread_id, thread_from_messages(thread_id, items))


def _page(limit: int, cursor: str | None) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(limit=limit, cursor=cursor)


def _store_label(integration_id: Any, raw: dict[str, Any]) -> dict[str, Any]:
    parsed = parse_label(raw)
    store.upsert(integration_id, LABEL, parsed["id"], parsed)
    return parsed


def _original(message_id: str) -> dict[str, Any]:
    return parse_message(GmailClient().get_message(message_id, format="full"))


def _headers_of(original: dict[str, Any]) -> dict[str, str]:
    raw = original.get("headers")
    if not isinstance(raw, dict):
        return {}
    return {str(key): str(value) for key, value in raw.items()}


def _draft_out(raw: dict[str, Any]) -> dict[str, Any]:
    message = raw.get("message") if isinstance(raw.get("message"), dict) else {}
    parsed = parse_message(message if isinstance(message, dict) else {})
    return {"id": str(raw.get("id") or ""), "message": parsed}


def _send_raw(
    request: Request,
    raw: bytes,
    *,
    thread_id: str | None = None,
) -> dict[str, Any]:
    sent = GmailClient().send_message(encode_raw(raw), thread_id=thread_id)
    message_id = str(sent.get("id") or "")
    if not message_id:
        raise ApiError("invalid_request", "Gmail did not return the sent message id.")
    integration = get_connector_integration(request)
    return _store_message(integration.id, message_id)


@router.post(
    "/messages/send",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Send a Gmail message",
        what="Builds a MIME message from the fields and sends it through Gmail. The server sets the From address.",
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
        what="Sends a reply in the same thread, with In-Reply-To and References set from the original.",
        when="Use it to answer the sender. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the reply. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
        request_example={"text": "Thanks."},
    ),
)
def reply_message(request: Request, message_id: MessageId, body: ReplyIn) -> dict[str, Any]:
    original = _original(message_id)
    headers = _headers_of(original)
    raw = build_message(
        to=[reply_recipient(headers)],
        cc=body.cc,
        bcc=body.bcc,
        subject=reply_subject(str(original.get("subject") or "")),
        text=body.text,
        html=body.html,
        attachments=[item.model_dump() for item in body.attachments],
        headers=body.headers,
        from_address=_connected_email() or None,
        in_reply_to=message_id_of(headers) or None,
        references=references_for(headers) or None,
    )
    return _send_raw(request, raw, thread_id=thread_id_for_reply(str(original.get("threadId") or "")) or None)


@router.post(
    "/messages/{message_id}/reply-all",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Reply to every recipient of a Gmail message",
        what="Sends a reply-all in the same thread. The connected address and repeated addresses are left out.",
        when="Use it to answer everyone on the message. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the reply. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
        request_example={"text": "Thanks all."},
    ),
)
def reply_all_message(request: Request, message_id: MessageId, body: ReplyIn) -> dict[str, Any]:
    original = _original(message_id)
    headers = _headers_of(original)
    to, cc = reply_all_recipients(headers, _connected_email())
    extra_cc = [item for item in body.cc if item]
    raw = build_message(
        to=to,
        cc=cc + extra_cc,
        bcc=body.bcc,
        subject=reply_subject(str(original.get("subject") or "")),
        text=body.text,
        html=body.html,
        attachments=[item.model_dump() for item in body.attachments],
        headers=body.headers,
        from_address=_connected_email() or None,
        in_reply_to=message_id_of(headers) or None,
        references=references_for(headers) or None,
    )
    return _send_raw(request, raw, thread_id=thread_id_for_reply(str(original.get("threadId") or "")) or None)


@router.post(
    "/messages/{message_id}/forward",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Forward a Gmail message",
        what="Forwards the message in the same thread, with In-Reply-To and References set from the original.",
        when="Use it to pass a message on. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the forward. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
        request_example={"to": ["grace@example.com"], "text": "FYI"},
    ),
)
def forward_message(request: Request, message_id: MessageId, body: ForwardIn) -> dict[str, Any]:
    original = _original(message_id)
    headers = _headers_of(original)
    text = body.text if body.text is not None else ""
    raw = build_message(
        to=body.to,
        cc=body.cc,
        bcc=body.bcc,
        subject=body.subject or forward_subject(str(original.get("subject") or "")),
        text=forward_body(text or str(original.get("textBody") or ""), headers),
        html=body.html,
        attachments=[item.model_dump() for item in body.attachments],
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
    created = GmailClient().create_draft(encode_raw(_compose_bytes(body)))
    draft_id = str(created.get("id") or "")
    full = GmailClient().get_draft(draft_id) if draft_id else created
    parsed = _draft_out(full)
    message = parsed["message"]
    if message.get("id"):
        integration = get_connector_integration(request)
        store.upsert(integration.id, MESSAGE, str(message["id"]), message)
        thread_id = str(message.get("threadId") or "")
        if thread_id:
            _store_thread(integration.id, thread_id)
    return parsed


@router.patch(
    "/drafts/{draft_id}",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Update a Gmail draft",
        what="Replaces the draft with a new MIME message built from the fields.",
        when="Use it to change an unsent draft. Send an `Idempotency-Key` so a retry does not apply twice.",
        side_effects="Gmail updates the draft. The stored message is written at once.",
        errors=WRITE_ERRORS,
        response=DraftOut,
        request_example={"to": ["alan@example.com"], "subject": "Notes", "text": "Updated."},
    ),
)
def update_draft(request: Request, draft_id: DraftId, body: ComposeIn) -> dict[str, Any]:
    GmailClient().update_draft(draft_id, encode_raw(_compose_bytes(body)))
    full = GmailClient().get_draft(draft_id)
    parsed = _draft_out(full)
    message = parsed["message"]
    if message.get("id"):
        integration = get_connector_integration(request)
        store.upsert(integration.id, MESSAGE, str(message["id"]), message)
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
    message_id = str(message.get("id") or "")
    if message_id:
        integration = get_connector_integration(request)
        store.soft_delete(integration.id, MESSAGE, message_id)
    return {"id": draft_id, "deleted": True}


@router.post(
    "/drafts/{draft_id}/send",
    dependencies=[Depends(require_read_write), Depends(require_idempotency)],
    **endpoint_docs(
        summary="Send a Gmail draft",
        what="Sends one draft. The draft is removed after Gmail accepts it.",
        when="Use it to send a draft that was saved earlier. Send an `Idempotency-Key` so a retry does not send twice.",
        side_effects="Gmail sends the message. The stored message and thread are written at once.",
        errors=WRITE_ERRORS,
        response=MessageOut,
    ),
)
def send_draft(request: Request, draft_id: DraftId) -> dict[str, Any]:
    sent = GmailClient().send_draft(draft_id)
    message_id = str(sent.get("id") or "")
    if not message_id:
        raise ApiError("invalid_request", "Gmail did not return the sent message id.")
    integration = get_connector_integration(request)
    return _store_message(integration.id, message_id)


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
    label_id = str(created.get("id") or "")
    detail = GmailClient().get_label(label_id) if label_id else created
    integration = get_connector_integration(request)
    return _store_label(integration.id, detail)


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
    updated = GmailClient().update_label(label_id, body.name)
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
