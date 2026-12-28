"""Gmail resource declarations: messages, threads, and labels."""

from __future__ import annotations

from app.kit import FilterableField, ResourceType

MESSAGE = "gmail.message"
THREAD = "gmail.thread"
LABEL = "gmail.label"

RESOURCE_TYPES = [
    ResourceType(
        name=MESSAGE,
        schema={
            "type": "object",
            "required": ["id", "threadId"],
            "properties": {
                "id": {"type": "string", "description": "The Gmail message id.", "examples": ["18f0a1"]},
                "threadId": {"type": "string", "description": "The thread this message belongs to.", "examples": ["18f0a0"]},
                "historyId": {"type": "string", "description": "The mailbox history id on this message.", "examples": ["12345"]},
                "labelIds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The labels on the message.",
                    "examples": [["INBOX", "UNREAD"]],
                },
                "from": {"type": "string", "description": "The From header.", "examples": ["Ada Lovelace <ada@example.com>"]},
                "to": {"type": "string", "description": "The To header.", "examples": ["alan@example.com"]},
                "cc": {"type": "string", "description": "The Cc header.", "examples": [""]},
                "bcc": {"type": "string", "description": "The Bcc header.", "examples": [""]},
                "replyTo": {"type": "string", "description": "The Reply-To header.", "examples": [""]},
                "subject": {"type": "string", "description": "The decoded subject.", "examples": ["Notes"]},
                "date": {
                    "type": "string",
                    "description": "When the message was sent, ISO 8601.",
                    "examples": ["2026-01-02T03:04:05Z"],
                },
                "snippet": {"type": "string", "description": "The short preview from Gmail.", "examples": ["See you then."]},
                "textBody": {"type": "string", "description": "The plain text body.", "examples": ["See you then."]},
                "htmlBody": {"type": "string", "description": "The HTML body.", "examples": ["<p>See you then.</p>"]},
                "headers": {
                    "type": "object",
                    "description": "Every header, with encoded values decoded.",
                    "examples": [{"From": "Ada Lovelace <ada@example.com>", "Subject": "Notes"}],
                },
                "size": {"type": "integer", "description": "The size Gmail estimates, in bytes.", "examples": [2048]},
                "isUnread": {"type": "boolean", "description": "True when the message has the UNREAD label.", "examples": [True]},
                "hasAttachments": {
                    "type": "boolean",
                    "description": "True when the message has at least one attachment.",
                    "examples": [False],
                },
                "attachments": {
                    "type": "array",
                    "description": "Attachment details. The files themselves are not stored.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description": "The Gmail attachment id.", "examples": ["att-1"]},
                            "partId": {"type": "string", "description": "The MIME part id.", "examples": ["1"]},
                            "filename": {"type": "string", "description": "The file name.", "examples": ["notes.pdf"]},
                            "mimeType": {"type": "string", "description": "The MIME type.", "examples": ["application/pdf"]},
                            "size": {"type": "integer", "description": "The size in bytes.", "examples": [1024]},
                        },
                    },
                    "examples": [[]],
                },
            },
        },
        filterable_fields=(
            FilterableField(path="threadId", type="string"),
            FilterableField(path="from", type="string"),
            FilterableField(path="to", type="string"),
            FilterableField(path="subject", type="string"),
            FilterableField(path="date", type="datetime"),
            FilterableField(path="labelIds", type="string list"),
            FilterableField(path="isUnread", type="boolean"),
            FilterableField(path="hasAttachments", type="boolean"),
        ),
        searchable_fields=("subject", "textBody"),
    ),
    ResourceType(
        name=THREAD,
        schema={
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string", "description": "The Gmail thread id.", "examples": ["18f0a0"]},
                "subject": {"type": "string", "description": "The subject of the first message.", "examples": ["Notes"]},
                "participants": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The addresses that appear on the thread.",
                    "examples": [["Ada Lovelace <ada@example.com>", "alan@example.com"]],
                },
                "messageIds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The message ids in date order.",
                    "examples": [["18f0a1"]],
                },
                "lastMessageDate": {
                    "type": "string",
                    "description": "When the last message was sent, ISO 8601.",
                    "examples": ["2026-01-02T03:04:05Z"],
                },
            },
        },
        searchable_fields=("subject",),
    ),
    ResourceType(
        name=LABEL,
        schema={
            "type": "object",
            "required": ["id", "name"],
            "properties": {
                "id": {"type": "string", "description": "The Gmail label id.", "examples": ["INBOX"]},
                "name": {"type": "string", "description": "The label name.", "examples": ["INBOX"]},
                "type": {"type": "string", "description": "system or user.", "examples": ["system"]},
                "messageCount": {"type": "integer", "description": "How many messages have this label.", "examples": [12]},
                "unreadCount": {"type": "integer", "description": "How many unread messages have this label.", "examples": [3]},
            },
        },
    ),
]
