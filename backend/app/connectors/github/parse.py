"""Turn GitHub's answers into the stored records."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

COMMENT_KIND = "comment"
REVIEW_KIND = "review_comment"


def parse_repository(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(raw["id"]),
        "fullName": _text(raw["full_name"]),
        "description": _text(raw.get("description")),
        "visibility": _text(raw.get("visibility")) or ("private" if raw.get("private") else "public"),
        "archived": bool(raw.get("archived")),
        "defaultBranch": _text(raw.get("default_branch")),
        "topics": [_text(topic) for topic in raw.get("topics") or []],
        "url": _text(raw.get("html_url")),
    }


def is_pull_request(raw: dict[str, Any]) -> bool:
    """GitHub lists pull requests as issues too, with another id. They are stored once, from their own list."""

    return bool(raw.get("pull_request"))


def parse_issue(raw: dict[str, Any], repository: dict[str, Any]) -> dict[str, Any]:
    return {
        **_thread(raw, repository),
        "state": _text(raw.get("state")),
        "stateReason": _text(raw.get("state_reason")),
        "type": _text(_dict(raw.get("type")).get("name")),
    }


def parse_pull_request(raw: dict[str, Any], repository: dict[str, Any]) -> dict[str, Any]:
    merged_at = utc(raw.get("merged_at"))
    return {
        **_thread(raw, repository),
        "state": "merged" if merged_at else _text(raw.get("state")),
        "draft": bool(raw.get("draft")),
        "reviewers": _logins(raw.get("requested_reviewers")),
        "sourceBranch": _text(_dict(raw.get("head")).get("ref")),
        "targetBranch": _text(_dict(raw.get("base")).get("ref")),
        "mergedAt": merged_at,
    }


def parse_comment(raw: dict[str, Any], repository: dict[str, Any]) -> dict[str, Any]:
    return _comment(raw, repository, COMMENT_KIND, raw["issue_url"])


def parse_review_comment(raw: dict[str, Any], repository: dict[str, Any]) -> dict[str, Any]:
    return _comment(raw, repository, REVIEW_KIND, raw["pull_request_url"])


def parse_release(raw: dict[str, Any], repository: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(raw["id"]),
        **_place(repository),
        "tag": _text(raw.get("tag_name")),
        "name": _text(raw.get("name")),
        "body": _text(raw.get("body")),
        "author": _login(raw.get("author")),
        "draft": bool(raw.get("draft")),
        "prerelease": bool(raw.get("prerelease")),
        "url": _text(raw.get("html_url")),
        "createdAt": utc(raw.get("created_at")),
        "publishedAt": utc(raw.get("published_at")),
    }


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


def _thread(raw: dict[str, Any], repository: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(raw["id"]),
        **_place(repository),
        "number": int(raw["number"]),
        "title": _text(raw.get("title")),
        "body": _text(raw.get("body")),
        "author": _login(raw.get("user")),
        "assignees": _logins(raw.get("assignees")),
        "labels": [_text(_dict(label).get("name") or label) for label in raw.get("labels") or []],
        "milestone": _text(_dict(raw.get("milestone")).get("title")),
        "url": _text(raw.get("html_url")),
        "createdAt": utc(raw.get("created_at")),
        "updatedAt": utc(raw.get("updated_at")),
        "closedAt": utc(raw.get("closed_at")),
    }


def _comment(raw: dict[str, Any], repository: dict[str, Any], kind: str, parent_url: str) -> dict[str, Any]:
    return {
        # Comments and review comments have separate ids on GitHub, so two of them can have the same number.
        "id": f"{kind}-{raw['id']}",
        "kind": kind,
        **_place(repository),
        "number": int(parent_url.rpartition("/")[2]),
        "author": _login(raw.get("user")),
        "body": _text(raw.get("body")),
        "path": _text(raw.get("path")),
        "url": _text(raw.get("html_url")),
        "createdAt": utc(raw.get("created_at")),
        "updatedAt": utc(raw.get("updated_at")),
    }


def _place(repository: dict[str, Any]) -> dict[str, Any]:
    return {"repositoryId": repository["id"], "repository": repository["fullName"]}


def _login(user: Any) -> str:
    # GitHub does not tell logins apart by case, so one form makes them easy to compare.
    return _text(_dict(user).get("login")).lower()


def _logins(users: Any) -> list[str]:
    return [login for login in map(_login, users or []) if login]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    # Postgres cannot store a NUL character or half of a surrogate pair.
    return "" if value is None else str(value).replace("\x00", "").encode("utf-8", "ignore").decode()
