from __future__ import annotations

from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

from app.connectors.gmail.mime import (
    build_message,
    forward_subject,
    message_id_of,
    references_for,
    reply_all_recipients,
    reply_recipient,
    reply_subject,
    thread_id_for_reply,
)

ORIGINAL = {
    "From": "Ada Lovelace <ada@example.com>",
    "To": "Read User <read.user@gmail.com>, Alan Turing <alan@example.com>",
    "Cc": "Alan Turing <alan@example.com>, Grace Hopper <grace@example.com>",
    "Subject": "Notes",
    "Message-ID": "<orig-1@example.com>",
    "References": "<earlier@example.com>",
    "Date": "Sun, 20 Dec 2026 12:00:00 +0000",
}


def _parse(raw: bytes) -> EmailMessage:
    parsed = BytesParser(policy=policy.default).parsebytes(raw)
    assert isinstance(parsed, EmailMessage)
    return parsed


def test_reply() -> None:
    connected = "read.user@gmail.com"
    in_reply_to = message_id_of(ORIGINAL)
    references = references_for(ORIGINAL)
    reply = _parse(
        build_message(
            to=[reply_recipient(ORIGINAL)],
            subject=reply_subject(ORIGINAL["Subject"]),
            text="Thanks.",
            from_address=connected,
            in_reply_to=in_reply_to,
            references=references,
        )
    )
    assert reply["In-Reply-To"] == "<orig-1@example.com>"
    assert "<orig-1@example.com>" in str(reply["References"])
    assert "<earlier@example.com>" in str(reply["References"])
    assert "ada@example.com" in str(reply["To"])

    to, cc = reply_all_recipients(ORIGINAL, connected)
    joined = " ".join(to + cc).lower()
    assert "read.user@gmail.com" not in joined
    assert joined.count("alan@example.com") == 1
    assert "ada@example.com" in joined
    assert "grace@example.com" in joined
    reply_all = _parse(
        build_message(
            to=to,
            cc=cc,
            subject=reply_subject(ORIGINAL["Subject"]),
            text="Thanks all.",
            from_address=connected,
            in_reply_to=in_reply_to,
            references=references,
        )
    )
    assert reply_all["In-Reply-To"] == "<orig-1@example.com>"
    assert "<orig-1@example.com>" in str(reply_all["References"])

    forwarded = _parse(
        build_message(
            to=["ops@example.com"],
            subject=forward_subject(ORIGINAL["Subject"]),
            text="FYI",
            from_address=connected,
            in_reply_to=in_reply_to,
            references=references,
        )
    )
    assert forwarded["In-Reply-To"] == "<orig-1@example.com>"
    assert "<orig-1@example.com>" in str(forwarded["References"])
    assert thread_id_for_reply("thr-keep") == "thr-keep"


def test_non_english_and_attachment() -> None:
    raw = build_message(
        to=["山田@example.com"],
        subject="こんにちは",
        text="本文",
        html="<p>本文</p>",
        attachments=[
            {
                "filename": "notes.txt",
                "mime_type": "text/plain",
                "content": "5pel5pys6Kqe",
            }
        ],
        from_address="ada@example.com",
    )
    parsed = _parse(raw)
    assert "こんにちは" in str(parsed["Subject"])
    assert parsed.is_multipart()
