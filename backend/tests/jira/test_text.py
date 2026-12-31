from __future__ import annotations

from typing import Any

import pytest
from fakes.jira import doc, paragraph

from app.connectors.jira.text import field_text, rich_text


def node(kind: str, *content: Any, **attrs: Any) -> dict[str, Any]:
    return {"type": kind, "content": list(content), "attrs": attrs}


def item(*content: Any) -> dict[str, Any]:
    return node("listItem", *content)


def link(text: str, address: str) -> dict[str, Any]:
    return {"type": "text", "text": text, "marks": [{"type": "strong"}, {"type": "link", "attrs": {"href": address}}]}


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        (None, ""),
        ("plain text", "plain text"),
        (doc(), ""),
        (doc(paragraph("One"), paragraph("Two")), "One\nTwo"),
        (doc(paragraph("One", {"type": "hardBreak"}, "Two")), "One\nTwo"),
        (doc(paragraph("Ask ", {"type": "mention", "attrs": {"id": "1", "text": "@Ana"}}, " now")), "Ask @Ana now"),
        (doc(paragraph("See ", link("the plan", "https://example.com/p"))), "See the plan (https://example.com/p)"),
        (doc(paragraph(link("https://example.com", "https://example.com"))), "https://example.com"),
        (doc(paragraph({"type": "inlineCard", "attrs": {"url": "https://example.com/c"}})), "https://example.com/c"),
        (doc(paragraph("By ", {"type": "date", "attrs": {"timestamp": "1767916800000"}})), "By 2026-01-09"),
        (doc(paragraph({"type": "status", "attrs": {"text": "BLOCKED"}})), "BLOCKED"),
        (doc(paragraph({"type": "emoji", "attrs": {"shortName": ":fire:", "text": "🔥"}})), "🔥"),
        (doc(node("bulletList", item(paragraph("a")), item(paragraph("b")))), "- a\n- b"),
        (doc(node("orderedList", item(paragraph("a")), item(paragraph("b")), order=3)), "3. a\n4. b"),
        (
            doc(node("bulletList", item(paragraph("a"), node("bulletList", item(paragraph("in")))))),
            "- a\n  - in",
        ),
        (
            doc(
                node(
                    "taskList",
                    node("taskItem", {"type": "text", "text": "a"}, state="DONE"),
                    node("taskItem", {"type": "text", "text": "b"}, state="TODO"),
                )
            ),
            "[x] a\n[ ] b",
        ),
        (
            doc(
                node(
                    "table",
                    node("tableRow", node("tableHeader", paragraph("Name")), node("tableHeader", paragraph("Cost"))),
                    node("tableRow", node("tableCell", paragraph("Server")), node("tableCell", paragraph("5"))),
                )
            ),
            "Name | Cost\nServer | 5",
        ),
        (
            doc(*({"type": "blockCard", "attrs": {"url": f"https://e.example/{name}"}} for name in "ab")),
            "https://e.example/a\nhttps://e.example/b",
        ),
        (doc(node("mediaSingle", {"type": "media", "attrs": {"alt": "A plan"}}), paragraph("x")), "A plan\nx"),
        (doc(node("panel", paragraph("Careful"))), "Careful"),
        (doc(node("expand", paragraph("inside"), title="More")), "More\ninside"),
        (doc(node("codeBlock", {"type": "text", "text": "x = 1\ny = 2"})), "x = 1\ny = 2"),
        (doc(node("aNewKind", paragraph("still read"))), "still read"),
        (doc(paragraph("a\x00b\ud83d")), "ab"),
    ],
)
def test_rich_text_becomes_readable(document: Any, expected: str) -> None:
    assert rich_text(document) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        ([], ""),
        (5.0, "5"),
        (2.5, "2.5"),
        (0, "0"),
        (True, "true"),
        ("text", "text"),
        ({"value": "Blue"}, "Blue"),
        ({"value": "Europe", "child": {"value": "France"}}, "Europe - France"),
        ({"accountId": "1", "displayName": "Ana Ruiz"}, "Ana Ruiz"),
        ([{"value": "a"}, {"value": "b"}], "a, b"),
        (doc(paragraph("rich")), "rich"),
        ({"unknown": 1}, ""),
    ],
)
def test_a_custom_field_of_any_type_becomes_text(value: Any, expected: str) -> None:
    assert field_text(value) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({}, ""),
        ({"visibility": {"type": "role", "value": "Administrators"}}, "Administrators"),
        ({"visibility": {"type": "group", "identifier": "a-group-id"}}, "a-group-id"),
        ({"jsdPublic": True}, ""),
        ({"jsdPublic": False}, "Internal note"),
    ],
)
def test_who_may_see_a_comment(raw: dict[str, Any], expected: str) -> None:
    from app.connectors.jira.parse import parse_comment

    issue = {"id": "1", "key": "WEB-1", "projectId": "100"}
    assert parse_comment({"id": "9", **raw}, issue)["restrictedTo"] == expected
