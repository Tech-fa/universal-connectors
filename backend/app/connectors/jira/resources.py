"""Jira resource declarations: projects, issues, comments and sprints."""

from __future__ import annotations

from typing import Any

from app.kit import FilterableField, ResourceType

SLUG = "jira"
PROJECT = "jira.project"
ISSUE = "jira.issue"
COMMENT = "jira.comment"
SPRINT = "jira.sprint"

Properties = dict[str, dict[str, Any]]


def _field(kind: str | list[str], description: str, example: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, "examples": [example]}


def _strings(description: str, example: list[str]) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}, "description": description, "examples": [example]}


def _objects(properties: Properties, description: str) -> dict[str, Any]:
    example = {name: item["examples"][0] for name, item in properties.items()}
    return {
        "type": "array",
        "items": {"type": "object", "properties": properties},
        "description": description,
        "examples": [[example]],
    }


LINK_PROPERTIES: Properties = {
    "relation": _field("string", "How this issue relates to the other one, in Jira's words.", "is blocked by"),
    "id": _field("string", "The Jira id of the other issue.", "10007"),
    "key": _field("string", "The key of the other issue.", "WEB-7"),
    "summary": _field("string", "The title of the other issue.", "Order the certificate"),
    "status": _field("string", "The status of the other issue.", "In Progress"),
}

CUSTOM_FIELD_PROPERTIES: Properties = {
    "id": _field("string", "The Jira id of the field.", "customfield_10042"),
    "name": _field("string", "The name of the field, as Jira shows it.", "Story points"),
    "value": _field("string", "The value as text. Several values are separated by commas.", "5"),
}

PROJECT_PROPERTIES: Properties = {
    "id": _field("string", "The Jira id of the project. It stays the same when the key changes.", "10000"),
    "key": _field("string", "The key, which starts the key of each issue.", "WEB"),
    "name": _field("string", "The name of the project.", "Website"),
    "type": _field("string", "software, business or service_desk, or empty.", "software"),
    "url": _field("string", "The page of the project in Jira.", "https://example.atlassian.net/browse/WEB"),
}

ISSUE_PROPERTIES: Properties = {
    "id": _field("string", "The Jira id of the issue. It stays the same when the issue moves.", "10012"),
    "key": _field("string", "The key of the issue. It changes when the issue moves to another project.", "WEB-12"),
    "projectId": _field("string", "The Jira id of the project.", "10000"),
    "projectKey": _field("string", "The key of the project.", "WEB"),
    "summary": _field("string", "The title.", "Renew the certificate"),
    "description": _field("string", "The description as plain text, or empty.", "It expires on Friday."),
    "type": _field("string", "The issue type, such as Bug, Task, Story or Epic.", "Task"),
    "status": _field("string", "The status, as Jira shows it.", "In Progress"),
    "statusCategory": _field(
        "string", "todo, in_progress or done. Every status of every project belongs to one.", "in_progress"
    ),
    "priority": _field("string", "The priority, or empty.", "High"),
    "resolution": _field("string", "How it was resolved, or empty while it is open.", ""),
    "assigneeId": _field("string", "The account id of the assignee, or empty.", "5b10ac8d82e05b22cc7d4ef5"),
    "assigneeName": _field("string", "The name of the assignee, or empty.", "Ana Ruiz"),
    "assigneeEmail": _field(
        "string", "The email address of the assignee in lower case. Empty when they hide it.", "ana@example.com"
    ),
    "reporterId": _field("string", "The account id of the reporter, or empty.", "5b10ac8d82e05b22cc7d4ef6"),
    "reporterName": _field("string", "The name of the reporter, or empty.", "Ben Okafor"),
    "labels": _strings("The labels.", ["security"]),
    "components": _strings("The names of the components.", ["Hosting"]),
    "fixVersions": _strings("The names of the versions that it is planned for.", ["2.4"]),
    "parentId": _field("string", "The Jira id of the epic or other parent, or empty.", "10001"),
    "parentKey": _field("string", "The key of the epic or other parent, or empty.", "WEB-1"),
    "sprintIds": _strings("The ids of every sprint it was in, with the closed ones.", ["37"]),
    "links": _objects(LINK_PROPERTIES, "Links to other issues, such as those that block this one."),
    "customFields": _objects(CUSTOM_FIELD_PROPERTIES, "The custom fields that have a value."),
    "dueDate": _field(["string", "null"], "The due date, or null.", "2026-01-09"),
    "url": _field("string", "The page of the issue in Jira.", "https://example.atlassian.net/browse/WEB-12"),
    "createdAt": _field(["string", "null"], "When it was made, ISO 8601 in UTC, or null.", "2026-01-02T09:30:00+00:00"),
    "updatedAt": _field(["string", "null"], "When it last changed, ISO 8601 in UTC, or null.", "2026-01-05T11:00:00+00:00"),
    "resolvedAt": _field(["string", "null"], "When it was resolved, ISO 8601 in UTC, or null.", None),
}

COMMENT_PROPERTIES: Properties = {
    "id": _field("string", "The Jira id of the comment.", "10100"),
    "issueId": _field("string", "The Jira id of the issue.", "10012"),
    "issueKey": _field("string", "The key of the issue.", "WEB-12"),
    "projectId": _field("string", "The Jira id of the project.", "10000"),
    "authorId": _field("string", "The account id of the author, or empty.", "5b10ac8d82e05b22cc7d4ef6"),
    "authorName": _field("string", "The name of the author, or empty.", "Ben Okafor"),
    "body": _field("string", "The comment as plain text.", "Waiting for the supplier."),
    "restrictedTo": _field("string", "The role or group that may see it in Jira, Internal note, or empty when anyone who sees the issue may.", ""),
    "createdAt": _field(["string", "null"], "When it was written, ISO 8601 in UTC, or null.", "2026-01-05T10:00:00+00:00"),
    "updatedAt": _field(["string", "null"], "When it last changed, ISO 8601 in UTC, or null.", "2026-01-05T10:00:00+00:00"),
}

SPRINT_PROPERTIES: Properties = {
    "id": _field("string", "The Jira id of the sprint.", "37"),
    "name": _field("string", "The name of the sprint.", "Sprint 12"),
    "state": _field("string", "future, active or closed.", "active"),
    "goal": _field("string", "The goal, or empty.", "Launch the shop"),
    "boardId": _field("string", "The board that the sprint was made on.", "5"),
    "boardName": _field("string", "The name of that board, or empty when this account may not see it.", "Web board"),
    "startAt": _field(["string", "null"], "When it starts, ISO 8601 in UTC, or null.", "2026-01-05T08:00:00+00:00"),
    "endAt": _field(["string", "null"], "When it should end, ISO 8601 in UTC, or null.", "2026-01-19T08:00:00+00:00"),
    "completedAt": _field(["string", "null"], "When it was closed, ISO 8601 in UTC, or null.", None),
}


def _resource(
    name: str, properties: Properties, filterable: dict[str, str], searchable: tuple[str, ...]
) -> ResourceType:
    return ResourceType(
        name=name,
        schema={"type": "object", "required": ["id"], "properties": properties},
        filterable_fields=tuple(FilterableField(path=path, type=kind) for path, kind in filterable.items()),
        searchable_fields=searchable,
    )


# Projects come first: "Sync now" in the web app syncs the first resource, and the jobs belong to this one.
RESOURCE_TYPES = [
    _resource(PROJECT, PROJECT_PROPERTIES, {"key": "string", "name": "string"}, ("key", "name")),
    _resource(
        ISSUE,
        ISSUE_PROPERTIES,
        {
            "id": "string",
            "key": "string",
            "projectId": "string",
            "type": "string",
            "status": "string",
            "statusCategory": "string",
            "assigneeId": "string",
            "assigneeName": "string",
            "assigneeEmail": "string",
            "parentId": "string",
            "parentKey": "string",
            "labels": "string list",
            "sprintIds": "string list",
            "createdAt": "datetime",
            "updatedAt": "datetime",
        },
        ("key", "summary", "description"),
    ),
    _resource(
        COMMENT,
        COMMENT_PROPERTIES,
        {"issueId": "string", "projectId": "string", "authorId": "string", "createdAt": "datetime"},
        ("body",),
    ),
    _resource(SPRINT, SPRINT_PROPERTIES, {"name": "string", "state": "string", "boardId": "string"}, ("name", "goal")),
]
