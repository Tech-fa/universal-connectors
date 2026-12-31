"""Turn Jira's answers into the stored records."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from .text import clean, field_text, rich_text

CATEGORIES = {"new": "todo", "indeterminate": "in_progress", "done": "done"}
SPRINT_FIELD = "com.pyxis.greenhopper.jira:gh-sprint"
# Values that only Jira itself can read: the order on a board, and a summary for the development panel.
HIDDEN_FIELDS = ("com.pyxis.greenhopper.jira:gh-lexo-rank", "com.atlassian.jira.plugins.jira-development-integration")


class Fields:
    """The custom fields of a site: their names, and which one holds the sprints."""

    def __init__(self, raw_fields: Iterable[dict[str, Any]]) -> None:
        self.names: dict[str, str] = {}
        self.sprints: list[str] = []
        for raw in raw_fields:
            kind = str(_dict(raw.get("schema")).get("custom") or "")
            if kind == SPRINT_FIELD:
                self.sprints.append(str(raw["id"]))
            elif raw.get("custom") and not kind.startswith(HIDDEN_FIELDS):
                self.names[str(raw["id"])] = clean(raw.get("name"))


def parse_project(raw: dict[str, Any], *, site: str) -> dict[str, Any]:
    key = clean(raw["key"])
    return {
        "id": str(raw["id"]),
        "key": key,
        "name": clean(raw.get("name")),
        "type": clean(raw.get("projectTypeKey")),
        "url": f"https://{site}/browse/{key}",
    }


def parse_issue(raw: dict[str, Any], fields: Fields, *, site: str) -> dict[str, Any]:
    values = _dict(raw.get("fields"))
    project, status = _dict(values.get("project")), _dict(values.get("status"))
    assignee, reporter = _dict(values.get("assignee")), _dict(values.get("reporter"))
    parent = _dict(values.get("parent"))
    category = clean(_dict(status.get("statusCategory")).get("key"))
    key = clean(raw["key"])
    return {
        "id": str(raw["id"]),
        "key": key,
        "projectId": clean(project.get("id")),
        "projectKey": clean(project.get("key")),
        "summary": clean(values.get("summary")),
        "description": rich_text(values.get("description")),
        "type": _name(values.get("issuetype")),
        "status": clean(status.get("name")),
        "statusCategory": CATEGORIES.get(category, category),
        "priority": _name(values.get("priority")),
        "resolution": _name(values.get("resolution")),
        "assigneeId": clean(assignee.get("accountId")),
        "assigneeName": clean(assignee.get("displayName")),
        "assigneeEmail": email_key(assignee.get("emailAddress")),
        "reporterId": clean(reporter.get("accountId")),
        "reporterName": clean(reporter.get("displayName")),
        "labels": [clean(label) for label in _list(values.get("labels"))],
        "components": [_name(item) for item in _list(values.get("components"))],
        "fixVersions": [_name(item) for item in _list(values.get("fixVersions"))],
        "parentId": clean(parent.get("id")),
        "parentKey": clean(parent.get("key")),
        "sprintIds": [str(item["id"]) for name in fields.sprints for item in _dicts(values.get(name))],
        "links": [_link(item) for item in _dicts(values.get("issuelinks"))],
        "customFields": [
            {"id": field_id, "name": name, "value": text}
            for field_id, name in fields.names.items()
            if (text := field_text(values.get(field_id)))
        ],
        "dueDate": clean(values.get("duedate")) or None,
        "url": f"https://{site}/browse/{key}",
        "createdAt": utc(values.get("created")),
        "updatedAt": utc(values.get("updated")),
        "resolvedAt": utc(values.get("resolutiondate")),
    }


def included_comments(raw: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The comments that came with an issue, or None when they are not all there."""

    found = _dict(_dict(raw.get("fields")).get("comment"))
    comments = found.get("comments")
    if not isinstance(comments, list) or not isinstance(found.get("total"), int) or len(comments) < found["total"]:
        return None
    return comments


def parse_comment(raw: dict[str, Any], issue: dict[str, Any]) -> dict[str, Any]:
    author = _dict(raw.get("author"))
    return {
        "id": str(raw["id"]),
        "issueId": issue["id"],
        "issueKey": issue["key"],
        "projectId": issue["projectId"],
        "authorId": clean(author.get("accountId")),
        "authorName": clean(author.get("displayName")),
        "body": rich_text(raw.get("body")),
        "restrictedTo": _audience(raw),
        "createdAt": utc(raw.get("created")),
        "updatedAt": utc(raw.get("updated")),
    }


def _audience(raw: dict[str, Any]) -> str:
    """Who may see a comment. In Jira Service Management, a comment can be kept from the customer."""

    visibility = _dict(raw.get("visibility"))
    named = clean(visibility.get("value")) or clean(visibility.get("identifier"))
    return named or ("Internal note" if raw.get("jsdPublic") is False else "")


def parse_sprint(raw: dict[str, Any], boards: dict[str, str]) -> dict[str, Any]:
    board_id = clean(raw.get("originBoardId"))
    return {
        "id": str(raw["id"]),
        "name": clean(raw.get("name")),
        "state": clean(raw.get("state")).lower(),
        "goal": clean(raw.get("goal")),
        "boardId": board_id,
        "boardName": boards.get(board_id, ""),
        "startAt": utc(raw.get("startDate")),
        "endAt": utc(raw.get("endDate")),
        "completedAt": utc(raw.get("completeDate")),
    }


def email_key(value: Any) -> str:
    return clean(value).strip().lower()


def read_moment(text: Any) -> datetime | None:
    """A time with an offset, or None when the text is not one that UTC can express."""

    try:
        moment = datetime.fromisoformat(str(text).strip())
        return None if moment.tzinfo is None else moment.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def utc(text: Any) -> str | None:
    moment = read_moment(text)
    return moment.isoformat() if moment else None


def _link(raw: dict[str, Any]) -> dict[str, Any]:
    side = "outward" if raw.get("outwardIssue") else "inward"
    other = _dict(raw.get(f"{side}Issue"))
    values = _dict(other.get("fields"))
    return {
        "relation": clean(_dict(raw.get("type")).get(side)),
        "id": clean(other.get("id")),
        "key": clean(other.get("key")),
        "summary": clean(values.get("summary")),
        "status": _name(values.get("status")),
    }


def _name(value: Any) -> str:
    return clean(_dict(value).get("name"))


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in _list(value) if isinstance(item, dict)]
