"""One Jira Cloud HTTP client: reads only, retries, and mapped errors.

An API token with scopes works only through api.atlassian.com, under the id of the site. Traffic with an API
token has no hourly quota, but a limit for each second: 100 GET calls on paid plans and 25 on Free (checked 30
December 2026).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timedelta
from itertools import batched
from typing import Any

import httpx

from app.kit import runtime
from app.kit.errors import ApiError, RateLimitError
from app.kit.jobs import job_context

from .errors import (
    BOARDS,
    SPRINTS,
    USER,
    WORK,
    map_error,
    rate_limited_error,
    site_error,
    unavailable_error,
    wait_seconds,
)
from .form import site_host

PROJECT_REF = re.compile(r"[A-Z][A-Z0-9_]*|[0-9]+")
CLOUD_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
PAGE = 100
ISSUE_PAGE = 100
ID_PAGE = 5000  # the most that Jira returns, and only when nothing but the id is asked for
PROJECTS_IN_QUERY = 100
# Jira's search shows a change a little later, so a sync looks back over the end of the one before.
OVERLAP = timedelta(minutes=5)
# Everything but what is not stored. Custom fields have ids that differ from site to site.
ISSUE_FIELDS = "*all,-attachment,-worklog,-votes,-watches,-timetracking"
RETRIES = 3
BACKOFF_START_SECONDS = 1.0
# A caller is waiting for the answer, so a longer wait is handed back with Retry-After instead.
LONGEST_WAIT_SECONDS = 8.0

Params = dict[str, str | list[str]]

_sleep: Callable[[float], None] = time.sleep


def set_sleeper(sleeper: Callable[[float], None] | None) -> None:
    """Replace the wait between tries in tests. Pass None to wait for real again."""

    global _sleep
    _sleep = sleeper or time.sleep


class JiraClient:
    """Read calls with the account and token from the form."""

    def __init__(self, settings: dict[str, Any], *, timeout: float = 60.0) -> None:
        site = site_host(settings)
        if site is None:
            raise site_error("that address")
        self.site = site
        self._auth = (str(settings.get("email") or "").strip(), str(settings.get("api_token") or "").strip())
        self._timeout = timeout
        self._cloud_id = ""

    def myself(self) -> dict[str, Any]:
        """The account of the token. Jira refuses a wrong token here, and never answers as an anonymous visitor."""

        return self._object("/rest/api/3/myself", {}, what="account of this token", scope=USER)

    def projects(self) -> list[dict[str, Any]]:
        """Every project whose issues the account can see."""

        params: Params = {"action": "browse"}
        found = self._pages("/rest/api/3/project/search", params, what="projects", scope=WORK)
        return [raw for raw in found if _is_live(raw)]

    def project(self, key_or_id: str) -> dict[str, Any] | None:
        """One project, also by a key that it had before. None when it is gone, archived or hidden."""

        if not PROJECT_REF.fullmatch(key_or_id):
            return None
        try:
            found = self._object(f"/rest/api/3/project/{key_or_id}", {}, what=f"project {key_or_id}", scope=WORK)
        except ApiError as exc:
            if exc.code != "not_found":
                raise
            return None
        return found if _is_live(found) else None

    def sees_a_project(self) -> bool:
        params: Params = {"action": "browse", "maxResults": "1"}
        return bool(self._values("/rest/api/3/project/search", params, what="projects", scope=WORK))

    def fields(self) -> list[dict[str, Any]]:
        found = self._get("/rest/api/3/field", {}, what="fields", scope=WORK)
        if not isinstance(found, list):
            raise unavailable_error()
        return found

    def boards(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """The boards of a project or of the site."""

        params: Params = {"projectKeyOrId": project_id} if project_id else {}
        return list(self._pages("/rest/agile/1.0/board", params, what="boards", scope=BOARDS))

    def sprints(self, board_id: str) -> list[dict[str, Any]]:
        """The sprints of a board, or none when Jira says that it has no sprints or is gone."""

        path = f"/rest/agile/1.0/board/{board_id}/sprint"
        try:
            return list(self._pages(path, {}, what=f"sprints of board {board_id}", scope=SPRINTS))
        except ApiError as exc:
            if exc.code not in {"invalid_request", "not_found"}:
                raise
            return []

    def can_read_sprints(self) -> None:
        """Raise when the token lacks a scope for boards or sprints. Checked with one board, or with none."""

        try:
            boards = self._values("/rest/agile/1.0/board", {"maxResults": "1"}, what="boards", scope=BOARDS)
            self.sprints(str(boards[0]["id"]) if boards else "0")
        except ApiError as exc:
            if not is_refusal(exc):
                raise

    def issue_ids(self, project_ids: Iterable[str], *, since: datetime | None = None) -> tuple[set[str], set[str]]:
        """The ids of all issues in these projects, or of those that changed since a moment.

        Also returns the projects that Jira does not let this account search. One of them spoils the question
        for all, so the others are then asked for one by one.
        """

        found: set[str] = set()
        refused: set[str] = set()
        for some in batched(sorted(project_ids), PROJECTS_IN_QUERY):
            try:
                found |= self._ids(some, since)
            except ApiError as exc:
                if exc.code != "invalid_request":
                    raise
                for project_id in some:
                    try:
                        found |= self._ids([project_id], since)
                    except ApiError as refusal:
                        if refusal.code != "invalid_request":
                            raise
                        refused.add(project_id)
        return found, refused

    def _ids(self, project_ids: Iterable[str], since: datetime | None) -> set[str]:
        condition = f"project in ({','.join(project_ids)})"
        if since is not None:
            # A time in JQL is read in the time zone of the account, so the question is how long ago. Jira
            # counts from the moment of the call, so the minutes are worked out right before it.
            minutes = max(0, int((runtime.now() - since + OVERLAP).total_seconds() // 60)) + 1
            condition = f'{condition} AND updated >= "-{minutes}m"'
        params: Params = {"fields": "id", "maxResults": str(ID_PAGE)}
        return {str(raw["id"]) for page in self._search(f"{condition} ORDER BY created ASC", params) for raw in page}

    def issues(self, ids: Iterable[str]) -> Iterator[list[dict[str, Any]]]:
        """Whole issues. Jira refuses the call when one is gone, or when it cannot load one of the fields."""

        params: Params = {"fields": ISSUE_FIELDS, "maxResults": str(ISSUE_PAGE), "failFast": "true"}
        yield from self._search(f"id in ({','.join(ids)}) ORDER BY created ASC", params)

    def issue(self, issue_id: str, *, fields: str = ISSUE_FIELDS, complete: bool = True) -> dict[str, Any]:
        """One issue. With ``complete`` false, a field that Jira cannot load is left out."""

        params: Params = {"fields": fields, "failFast": "true" if complete else "false"}
        return self._object(f"/rest/api/3/issue/{issue_id}", params, what=f"issue {issue_id}", scope=WORK)

    def comments(self, issue_id: str) -> list[dict[str, Any]]:
        path = f"/rest/api/3/issue/{issue_id}/comment"
        return list(self._pages(path, {}, what=f"issue {issue_id}", scope=WORK, name="comments"))

    def _search(self, jql: str, params: Params) -> Iterator[list[dict[str, Any]]]:
        token: str | None = None
        while True:
            asked: Params = {**params, "jql": jql, **({"nextPageToken": token} if token else {})}
            answer = self._object("/rest/api/3/search/jql", asked, what="issues", scope=WORK)
            yield _records(answer, "issues")
            token = answer.get("nextPageToken")
            if not token:
                return

    def _pages(
        self, path: str, params: Params, *, what: str, scope: str, name: str = "values"
    ) -> Iterator[dict[str, Any]]:
        start = 0
        while True:
            asked: Params = {**params, "startAt": str(start), "maxResults": str(PAGE)}
            answer = self._object(path, asked, what=what, scope=scope)
            records = _records(answer, name)
            yield from records
            start += len(records)
            last = answer.get("isLast")
            if not records or last is True or (last is None and start >= int(answer.get("total") or 0)):
                return

    def _values(self, path: str, params: Params, *, what: str, scope: str) -> list[dict[str, Any]]:
        """The first page of a list."""

        return _records(self._object(path, params, what=what, scope=scope), "values")

    def _object(self, path: str, params: Params, *, what: str, scope: str) -> dict[str, Any]:
        found = self._get(path, params, what=what, scope=scope)
        if not isinstance(found, dict):
            raise unavailable_error()
        return found

    def _get(self, path: str, params: Params, *, what: str, scope: str) -> Any:
        from app.connectors.jira import API_BASE

        url = f"{API_BASE}/ex/jira/{self._cloud()}{path}"
        response = self._try(lambda: httpx.get(url, params=params, auth=self._auth, timeout=self._timeout))
        if response.is_success:
            return _json(response)
        body = _json(response)
        raise map_error(response.status_code, body if isinstance(body, dict) else {}, what=what, scope=scope)

    def _cloud(self) -> str:
        """The id of the site. The site tells it to anyone, so this call does not carry the token."""

        from app.connectors.jira import SITE_BASE

        if not self._cloud_id:
            url = f"{SITE_BASE.format(site=self.site)}/_edge/tenant_info"
            response = self._try(lambda: httpx.get(url, timeout=self._timeout))
            body = _json(response) if response.is_success else None
            found = str(body.get("cloudId") or "") if isinstance(body, dict) else ""
            if not CLOUD_ID.fullmatch(found):
                raise site_error(self.site)
            self._cloud_id = found
        return self._cloud_id

    def _try(self, send: Callable[[], httpx.Response]) -> httpx.Response:
        """Send until there is an answer that a repeat would not change."""

        attempt = 0
        while True:
            try:
                response: httpx.Response | None = send()
            except httpx.HTTPError:
                response = None
            limited = response is not None and response.status_code == 429
            if response is not None and not limited and not response.is_server_error:
                if not response.is_success or _json(response) is not None:
                    return response
            wait = BACKOFF_START_SECONDS * 2.0**attempt
            if response is not None and limited:
                wait = wait_seconds(response)
            if attempt >= RETRIES or wait > LONGEST_WAIT_SECONDS:
                raise _gave_up(limited=limited, wait=wait)
            _sleep(wait)
            attempt += 1


def is_refusal(error: ApiError) -> bool:
    """True when this person may not see something. A missing scope is named in the details."""

    return error.code == "provider_scope_missing" and not error.details


def _records(answer: dict[str, Any], name: str) -> list[dict[str, Any]]:
    records = answer.get(name)
    if not isinstance(records, list):
        # A broken answer must not be mistaken for an empty list: stored records would look deleted.
        raise unavailable_error()
    return records


def _is_live(raw_project: dict[str, Any]) -> bool:
    return not raw_project.get("archived") and not raw_project.get("deleted")


def _gave_up(*, limited: bool, wait: float) -> ApiError | RateLimitError:
    if not limited:
        return unavailable_error()
    if _in_job():
        return RateLimitError("Jira rate-limited the sync.", retry_at=runtime.now() + timedelta(seconds=wait))
    return rate_limited_error(wait)


def _in_job() -> bool:
    try:
        job_context()
    except RuntimeError:
        return False
    return True


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None
