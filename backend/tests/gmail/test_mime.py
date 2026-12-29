from __future__ import annotations

from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from typing import Any

import pytest

from app.connectors.gmail.mime import (
    MAX_MESSAGE_BYTES,
    build_message,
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
from app.kit.errors import ApiError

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
            to=reply_recipients(ORIGINAL, connected),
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
        to=["山田 <yamada@例え.jp>"],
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
    assert str(parsed["Subject"]) == "こんにちは"
    assert parsed["To"].addresses[0].display_name == "山田"
    assert parsed["To"].addresses[0].addr_spec == "yamada@xn--r8jz45g.jp"
    plain, rich = parsed.get_body(("plain",)), parsed.get_body(("html",))
    assert plain is not None and plain.get_content().strip() == "本文"
    assert rich is not None and rich.get_content().strip() == "<p>本文</p>"
    files = list(parsed.iter_attachments())
    assert [item.get_filename() for item in files] == ["notes.txt"]
    assert files[0].get_payload(decode=True) == "日本語".encode()


def test_reply_recipients() -> None:
    me = "me@example.com"
    with_reply_to = {**ORIGINAL, "Reply-To": "List <list@example.com>, desk@example.com"}
    assert reply_recipients(with_reply_to, me) == ["List <list@example.com>", "desk@example.com"]
    to, _cc = reply_all_recipients(with_reply_to, me)
    assert to[:2] == ["List <list@example.com>", "desk@example.com"]
    assert not any("ada@example.com" in item for item in to)

    mine = {"From": f"Me <{me}>", "To": "alan@example.com", "Cc": "grace@example.com"}
    assert reply_recipients(mine, me) == ["alan@example.com"]
    assert reply_all_recipients(mine, me) == (["alan@example.com"], ["grace@example.com"])
    assert reply_recipients({"From": me, "To": me}, me) == [me]

    extra = reply_all_recipients(ORIGINAL, me, ["ME@example.com", "ALAN@example.com", "new@example.com"])[1]
    assert extra == ["Grace Hopper <grace@example.com>", "new@example.com"]

    # Real mail: a group with no address, and an encoded name with a comma in it.
    hidden = {"From": "=?utf-8?B?RMOtYXosIEFuYQ==?= <ana@example.com>", "To": "undisclosed-recipients:;"}
    to, cc = reply_all_recipients(hidden, me)
    assert cc == []
    sent = _parse(build_message(to=to, text="Hi"))
    assert [(item.display_name, item.addr_spec) for item in sent["To"].addresses] == [("Díaz, Ana", "ana@example.com")]


def test_forward_keeps_the_original() -> None:
    text = "FYI\n" + forward_body("Original text", ORIGINAL)
    rich = forward_html(None, "a < b", "<b>Original</b>", "Original text", ORIGINAL)
    assert "FYI" in text and "Original text" in text and "Ada Lovelace" in text
    assert "a &lt; b" in rich and "<b>Original</b>" in rich and "&lt;ada@example.com&gt;" in rich


@pytest.mark.parametrize(
    "headers",
    [
        {"From": "x@example.com"},
        {"bcc": "x@example.com"},
        {"Content-Type": "text/html"},
        {"To": "x@example.com"},
        {"Subject": "Second"},
        {"X-A": "one\r\nBcc: x@example.com"},
        {"X-A": "one\u2028two"},
        {"X-A\n": "one"},
        {"X A": "one"},
        {"X:A": "one"},
        {"": "one"},
        {"In-Reply-To": "<other@example.com>"},
    ],
)
def test_headers_refused(headers: dict[str, str]) -> None:
    with pytest.raises(ApiError) as refused:
        build_message(to=["a@example.com"], text="Hi", in_reply_to="<one@example.com>", headers=headers)
    assert refused.value.code == "invalid_request"


@pytest.mark.parametrize(
    "fields",
    [
        {"to": []},
        {"to": ["not an address"]},
        {"to": ["山田@example.com"]},
        {"to": ["a@example.com\nBcc: b@example.com"]},
        {"subject": "one\ntwo"},
        {"reply_to": "nobody"},
        {"attachments": [{"filename": "a", "mime_type": "text/", "content": "YQ=="}]},
        {"attachments": [{"filename": "a", "mime_type": "text/plain", "content": "%%%"}]},
    ],
)
def test_fields_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ApiError) as refused:
        build_message(**{"to": ["a@example.com"], "text": "Hi", **fields})
    assert refused.value.code == "invalid_request"


def test_too_large() -> None:
    # The file is under 25 MB, but the finished message is not.
    file = {"filename": "big.bin", "data": b"x" * (MAX_MESSAGE_BYTES * 4 // 5)}
    with pytest.raises(ApiError) as refused:
        build_message(to=["a@example.com"], text="Hi", attachments=[file])
    assert refused.value.status_code == 413
