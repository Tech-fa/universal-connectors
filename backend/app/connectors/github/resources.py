"""GitHub resource declarations: repositories, issues, pull requests, comments and releases."""

from __future__ import annotations

from typing import Any

from app.kit import FilterableField, ResourceType

SLUG = "github"
REPOSITORY = "github.repository"
ISSUE = "github.issue"
PULL_REQUEST = "github.pull_request"
COMMENT = "github.comment"
RELEASE = "github.release"

Properties = dict[str, dict[str, Any]]


def _field(kind: str | list[str], description: str, example: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, "examples": [example]}


def _strings(description: str, example: list[str]) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}, "description": description, "examples": [example]}


def _time(description: str, example: str | None) -> dict[str, Any]:
    return _field(["string", "null"], f"{description}, ISO 8601 in UTC, or null.", example)


# Every record says where it belongs.
PLACE: Properties = {
    "repositoryId": _field("string", "The GitHub id of the repository.", "1296269"),
    "repository": _field("string", "The full name of the repository.", "octo-org/website"),
}

REPOSITORY_PROPERTIES: Properties = {
    "id": _field("string", "The GitHub id of the repository. It stays the same when the name changes.", "1296269"),
    "fullName": _field("string", "The owner and the name.", "octo-org/website"),
    "description": _field("string", "The description, or empty.", "The public website"),
    "visibility": _field("string", "public, private or internal.", "private"),
    "archived": _field("boolean", "True when it is archived, so nothing in it changes any more.", False),
    "defaultBranch": _field("string", "The default branch.", "main"),
    "topics": _strings("The topics.", ["website"]),
    "url": _field("string", "The page of the repository on GitHub.", "https://github.com/octo-org/website"),
}

# What an issue and a pull request share.
_THREAD: Properties = {
    **PLACE,
    "number": _field("integer", "The number in the repository. Issues and pull requests share one series.", 42),
    "title": _field("string", "The title.", "Checkout fails on mobile"),
    "body": _field("string", "The text in Markdown, or empty.", "Steps to reproduce: ..."),
    "author": _field("string", "The login of the author in lower case, or empty.", "octocat"),
    "assignees": _strings("The logins of the assignees in lower case.", ["hubot"]),
    "labels": _strings("The names of the labels.", ["bug"]),
    "milestone": _field("string", "The title of the milestone, or empty.", "2.4"),
}
_THREAD_TIMES: Properties = {
    "createdAt": _time("When it was opened", "2026-01-02T09:30:00+00:00"),
    "updatedAt": _time("When it last changed. A new comment counts as a change", "2026-01-05T11:00:00+00:00"),
    "closedAt": _time("When it was closed", None),
}

ISSUE_PROPERTIES: Properties = {
    "id": _field("string", "The GitHub id of the issue.", "2001"),
    **_THREAD,
    "state": _field("string", "open or closed.", "open"),
    "stateReason": _field("string", "Why it is in this state: completed, not_planned, duplicate, reopened or empty.", ""),
    "type": _field("string", "The issue type that the organization uses, such as Bug, or empty.", "Bug"),
    "url": _field("string", "The page of the issue on GitHub.", "https://github.com/octo-org/website/issues/42"),
    **_THREAD_TIMES,
}

PULL_REQUEST_PROPERTIES: Properties = {
    "id": _field("string", "The GitHub id of the pull request.", "3001"),
    **_THREAD,
    "state": _field("string", "open, closed or merged. closed means closed without a merge.", "open"),
    "draft": _field("boolean", "True while it is a draft.", False),
    "reviewers": _strings("The logins, in lower case, of people whose review is still asked for.", ["hubot"]),
    "sourceBranch": _field("string", "The branch with the changes.", "fix-checkout"),
    "targetBranch": _field("string", "The branch that it is merged into.", "main"),
    "url": _field("string", "The page of the pull request on GitHub.", "https://github.com/octo-org/website/pull/43"),
    **_THREAD_TIMES,
    "mergedAt": _time("When it was merged", None),
}

COMMENT_PROPERTIES: Properties = {
    "id": _field("string", "The kind and the GitHub id of the comment.", "comment-5001"),
    "kind": _field("string", "comment, or review_comment for one on a line of a pull request.", "comment"),
    **PLACE,
    "number": _field("integer", "The number of the issue or pull request.", 42),
    "author": _field("string", "The login of the author in lower case, or empty.", "octocat"),
    "body": _field("string", "The text in Markdown.", "This also happens on tablets."),
    "path": _field("string", "The file that a review comment is about, or empty.", ""),
    "url": _field(
        "string", "The comment on GitHub.", "https://github.com/octo-org/website/issues/42#issuecomment-5001"
    ),
    "createdAt": _time("When it was written", "2026-01-05T10:00:00+00:00"),
    "updatedAt": _time("When it last changed", "2026-01-05T10:00:00+00:00"),
}

RELEASE_PROPERTIES: Properties = {
    "id": _field("string", "The GitHub id of the release.", "4001"),
    **PLACE,
    "tag": _field("string", "The Git tag.", "v2.4.0"),
    "name": _field("string", "The title, or empty.", "Version 2.4"),
    "body": _field("string", "The release notes in Markdown, or empty.", "Fixes the checkout on mobile."),
    "author": _field("string", "The login of the author in lower case, or empty.", "octocat"),
    "draft": _field("boolean", "True while it is not published. Only people who can push see drafts.", False),
    "prerelease": _field("boolean", "True when it is marked as not ready for production.", False),
    "url": _field(
        "string", "The page of the release on GitHub.", "https://github.com/octo-org/website/releases/tag/v2.4.0"
    ),
    "createdAt": _time("When the tagged commit was made", "2026-01-04T10:00:00+00:00"),
    "publishedAt": _time("When it was published", "2026-01-05T10:00:00+00:00"),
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


_THREAD_FILTERS = {
    "repositoryId": "string",
    "number": "number",
    "state": "string",
    "author": "string",
    "assignees": "string list",
    "labels": "string list",
    "milestone": "string",
    "createdAt": "datetime",
    "updatedAt": "datetime",
}

# Repositories come first: "Sync now" in the web app syncs the first resource, and the jobs belong to this one.
RESOURCE_TYPES = [
    _resource(REPOSITORY, REPOSITORY_PROPERTIES, {"fullName": "string"}, ("fullName", "description")),
    _resource(ISSUE, ISSUE_PROPERTIES, {**_THREAD_FILTERS, "type": "string"}, ("title", "body")),
    _resource(PULL_REQUEST, PULL_REQUEST_PROPERTIES, {**_THREAD_FILTERS, "reviewers": "string list"}, ("title", "body")),
    _resource(
        COMMENT,
        COMMENT_PROPERTIES,
        {
            "kind": "string",
            "repositoryId": "string",
            "number": "number",
            "author": "string",
            "createdAt": "datetime",
            "updatedAt": "datetime",
        },
        ("body",),
    ),
    _resource(
        RELEASE,
        RELEASE_PROPERTIES,
        {"repositoryId": "string", "tag": "string", "createdAt": "datetime", "publishedAt": "datetime"},
        ("tag", "name", "body"),
    ),
]
