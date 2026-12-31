"""Turn Jira's rich text (Atlassian Document Format) and field values into readable text."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

BLOCKS = frozenset(
    {"paragraph", "heading", "codeBlock", "blockquote", "panel", "rule", "mediaSingle", "mediaGroup", "decisionItem", "blockCard", "embedCard"}
)


def clean(value: Any) -> str:
    # Postgres cannot store a NUL character or half of a surrogate pair.
    return "" if value is None else str(value).replace("\x00", "").encode("utf-8", "ignore").decode()


def rich_text(value: Any) -> str:
    """The text of a document. A field that holds plain text is returned as it is."""

    if isinstance(value, dict):
        return "\n".join(line for line in _blocks(value) if line.strip()).strip()
    return clean(value).strip()


def field_text(value: Any) -> str:
    """The value of a custom field of any type, as a person would read it."""

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, list):
        return ", ".join(text for text in map(field_text, value) if text)
    if not isinstance(value, dict):
        return clean(value).strip()
    if value.get("type") == "doc":
        return rich_text(value)
    for name in ("value", "displayName", "name", "title", "key"):
        if value.get(name):
            child = field_text(value.get("child"))
            return f"{clean(value[name])} - {child}" if child else clean(value[name])
    return ""


def _blocks(node: dict[str, Any]) -> list[str]:
    """The lines of a block and of the blocks in it."""

    kind = node.get("type")
    children = _children(node)
    if not children:
        return [clean(_attrs(node).get("title")) or _inline(node)]
    if kind in {"bulletList", "orderedList", "taskList"}:
        return _list_lines(node, children)
    if kind == "table":
        return [" | ".join(" ".join(filter(str.strip, _blocks(cell))) for cell in _children(row)) for row in children]
    lines = [clean(_attrs(node).get("title"))] if kind in {"expand", "nestedExpand"} else []
    inline = ""
    for child in children:
        if child.get("type") in BLOCKS or _children(child) or child.get("type") == "table":
            lines.append(inline)
            inline = ""
            lines += _blocks(child)
        else:
            inline += _inline(child)
    return [*lines, inline]


def _list_lines(node: dict[str, Any], items: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    first = _attrs(node).get("order")
    number = first if isinstance(first, int) else 1
    for item in items:
        if item.get("type") == "taskList":
            lines += [f"  {line}" for line in _blocks(item)]
            continue
        mark = "- "
        if node.get("type") == "orderedList":
            mark = f"{number}. "
            number += 1
        elif item.get("type") == "taskItem":
            mark = "[x] " if _attrs(item).get("state") == "DONE" else "[ ] "
        inside = [line for line in _blocks(item) if line.strip()]
        lines += [f"{mark if index == 0 else '  '}{line}" for index, line in enumerate(inside)]
    return lines


def _inline(node: dict[str, Any]) -> str:
    kind, attrs = node.get("type"), _attrs(node)
    if kind == "text":
        return _with_link(node)
    if kind == "hardBreak":
        return "\n"
    if kind == "date":
        return _day(attrs.get("timestamp"))
    for name in ("text", "shortName", "url", "alt"):
        if attrs.get(name):
            return clean(attrs[name])
    return ""


def _with_link(node: dict[str, Any]) -> str:
    text = clean(node.get("text"))
    marks = node.get("marks")
    for mark in marks if isinstance(marks, list) else []:
        address = clean(_attrs(mark).get("href")) if mark.get("type") == "link" else ""
        if address and address != text:
            return f"{text} ({address})"
    return text


def _day(milliseconds: Any) -> str:
    try:
        return datetime.fromtimestamp(int(milliseconds) / 1000, timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _children(node: dict[str, Any]) -> list[dict[str, Any]]:
    content = node.get("content")
    return [child for child in content if isinstance(child, dict)] if isinstance(content, list) else []


def _attrs(node: dict[str, Any]) -> dict[str, Any]:
    attrs = node.get("attrs")
    return attrs if isinstance(attrs, dict) else {}
