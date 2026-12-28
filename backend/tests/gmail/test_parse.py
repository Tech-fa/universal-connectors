from __future__ import annotations

import json
from pathlib import Path

from app.connectors.gmail.parse import parse_message

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLES = ("plain", "html", "nested", "non_english", "attachments")


def test_samples_match_expected_json() -> None:
    for name in SAMPLES:
        raw = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
        expected = json.loads((FIXTURES / f"{name}.expected.json").read_text(encoding="utf-8"))
        parsed = parse_message(raw)
        assert parsed == expected, name
        for field in (
            "id",
            "threadId",
            "historyId",
            "labelIds",
            "from",
            "to",
            "cc",
            "bcc",
            "replyTo",
            "subject",
            "date",
            "snippet",
            "textBody",
            "htmlBody",
            "headers",
            "size",
            "isUnread",
            "hasAttachments",
            "attachments",
        ):
            assert field in parsed
        for attachment in parsed["attachments"]:
            assert set(attachment) == {"id", "partId", "filename", "mimeType", "size"}
