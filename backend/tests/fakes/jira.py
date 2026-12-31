"""In-process Jira Cloud used by tests. Localhost only.

It keeps the rules the connector depends on: a token with scopes that works only under the id of the site, a
missing scope that is a 401, a search that needs a condition and pages with a token, ids of which one unknown
spoils the whole search, times in JQL that count back from now, and boards that have no sprints.
"""

from __future__ import annotations

import base64
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from conftest import free_port

CLOUD = "cloud-uc159"
SITE = "example.atlassian.net"
SCOPES = {
    "read:jira-user",
    "read:jira-work",
    "read:board-scope:jira-software",
    "read:project:jira",
    "read:sprint:jira-software",
}
MESSAGES = {400: "The request is invalid.", 403: "You may not do this.", 404: "It does not exist."}
CATEGORIES = {"To Do": "new", "In Progress": "indeterminate", "Done": "done"}
FIELDS = [
    {"id": "summary", "name": "Summary", "custom": False, "schema": {"type": "string", "system": "summary"}},
    {"id": "customfield_1", "name": "Story points", "custom": True, "schema": {"custom": "x:float"}},
    {"id": "customfield_2", "name": "Team", "custom": True, "schema": {"custom": "x:select"}},
    {
        "id": "customfield_9",
        "name": "Sprint",
        "custom": True,
        "schema": {"custom": "com.pyxis.greenhopper.jira:gh-sprint"},
    },
    {"id": "customfield_8", "name": "Rank", "custom": True, "schema": {"custom": "com.pyxis.greenhopper.jira:gh-lexo-rank"}},
]
Answer = tuple[int, Any, dict[str, str]]


class FakeJira:
    """A site with the projects WEB, which has sprints, and OPS, which has none."""

    def __init__(self, now: datetime) -> None:
        self.now = now
        self.login = "ana@example.com:jira-token-uc159"
        self.scopes = set(SCOPES)
        self.projects = {"100": ("WEB", "Website"), "200": ("OPS", "Operations")}
        self.old_keys: dict[str, str] = {}
        self.fields = [dict(field) for field in FIELDS]
        self.boards: dict[str, dict[str, Any]] = {
            "5": {"id": 5, "name": "Web board", "type": "scrum", "project": "100"},
            "6": {"id": 6, "name": "Ops board", "type": "kanban", "project": "200"},
            "7": {"id": 7, "name": "Ops simple", "type": "simple", "project": "200"},
        }
        self.sprints: dict[str, dict[str, Any]] = {}
        self.issues: dict[str, dict[str, Any]] = {}
        # Issues that the search does not show yet, or still shows after they are gone.
        self.unindexed: set[str] = set()
        self.ghosts: set[str] = set()
        self.comments: dict[str, list[dict[str, Any]]] = {}
        self.page_size = 100
        self.comments_included = 20
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.methods: set[str] = set()
        self.logins: dict[str, set[str]] = {}
        # Calls still allowed before every call is answered with 429, or None for no limit.
        self.calls_left: int | None = None
        # Answers to give instead of the real one: (part of the path, status, body, headers), each once.
        self.answers: list[tuple[str, Answer]] = []
        # Called with the path before each answer, for what happens in the middle of a sync.
        self.before_answer: Any = None
        # Issues and projects that Jira cannot answer for: the id and the status it gives.
        self.broken: dict[str, int] = {}
        self._lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self.base_url = ""

    # What is in Jira

    def time(self, moment: datetime | None = None) -> str:
        """A time as Jira writes it: in the zone of the account, with no colon in the offset."""

        zone = timezone(timedelta(hours=-5))
        return (moment or self.now).astimezone(zone).strftime("%Y-%m-%dT%H:%M:%S.000%z")

    def add_issue(self, issue_id: str, key: str, summary: str = "A task", **fields: Any) -> dict[str, Any]:
        made = {
            "summary": summary,
            "description": None,
            "issuetype": {"name": "Task"},
            "status": _status("To Do"),
            "priority": {"name": "Medium"},
            "resolution": None,
            "assignee": None,
            "reporter": {"accountId": "BEN", "displayName": "Ben Okafor"},
            "labels": [],
            "components": [],
            "fixVersions": [],
            "issuelinks": [],
            "duedate": None,
            "created": self.time(),
            "updated": self.time(),
            "resolutiondate": None,
            "customfield_1": None,
            **fields,
        }
        self.issues[issue_id] = {"id": issue_id, "key": key, "fields": made}
        self.comments.setdefault(issue_id, [])
        return made

    def change(self, issue_id: str, **fields: Any) -> None:
        self.issues[issue_id]["fields"].update(fields, updated=self.time())

    def set_status(self, issue_id: str, name: str) -> None:
        self.change(issue_id, status=_status(name))

    def move(self, issue_id: str, key: str) -> None:
        self.issues[issue_id]["key"] = key
        self.change(issue_id)

    def delete(self, issue_id: str) -> None:
        del self.issues[issue_id]

    def comment(self, issue_id: str, comment_id: str, text: str, **more: Any) -> None:
        made = {
            "id": comment_id,
            "author": {"accountId": "BEN", "displayName": "Ben Okafor"},
            "body": doc(paragraph(text)),
            "created": self.time(),
            "updated": self.time(),
            **more,
        }
        self.comments[issue_id].append(made)
        self.change(issue_id)

    def add_sprint(self, sprint_id: int, name: str, state: str = "active", board: int = 5) -> dict[str, Any]:
        made = {"id": sprint_id, "name": name, "state": state, "originBoardId": board, "goal": "Launch"}
        self.sprints[str(sprint_id)] = made
        return made

    # What a test can change or see

    def answer(self, match: str, status: int, body: Any = None, headers: dict[str, str] | None = None) -> None:
        self.answers.append((match, (status, _error(status) if body is None else body, headers or {})))

    def paths(self, text: str = "") -> list[str]:
        return [path for path, _query in self.calls if text in path]

    def searches(self, text: str = "") -> list[str]:
        return [query["jql"] for path, query in self.calls if path.endswith("/search/jql") and text in query["jql"]]

    # The API

    def respond(self, path: str, query: dict[str, str], login: str) -> Answer:
        if self.before_answer is not None:
            self.before_answer(path)
        for index, (match, answer) in enumerate(self.answers):
            if match in path:
                del self.answers[index]
                return answer
        if path == f"/site/{SITE}/_edge/tenant_info":
            return 200, {"cloudId": CLOUD}, {}
        prefix = f"/ex/jira/{CLOUD}"
        if not path.startswith(prefix):
            return 404, {}, {}
        if login != self.login:
            return 401, {"code": 401, "message": "Unauthorized"}, {}
        if self.calls_left is not None:
            if self.calls_left == 0:
                return 429, {}, {"Retry-After": "60", "RateLimit-Reason": "jira-burst-based"}
            self.calls_left -= 1
        path = path.removeprefix(prefix)
        if not _needed(path) <= self.scopes:
            return 401, {"code": 401, "message": "Unauthorized; scope does not match"}, {}
        return self._read(path, path.strip("/").split("/")[3:], query)

    def _read(self, path: str, parts: list[str], query: dict[str, str]) -> Answer:
        if path.startswith("/rest/agile/"):
            return self._agile(parts, query)
        if parts == ["myself"]:
            return 200, {"accountId": "ANA", "displayName": "Ana Ruiz", "emailAddress": "ana@example.com"}, {}
        if parts == ["field"]:
            return 200, self.fields, {}
        if parts == ["project", "search"]:
            assert query["action"] == "browse"
            return self._paged([self._project(project_id) for project_id in self.projects], query)
        if parts[0] == "project":
            key = self.old_keys.get(parts[1], parts[1])
            found = [self._project(project_id) for project_id, item in self.projects.items() if parts[1] == project_id or item[0] == key]
            return (200, found[0], {}) if found else (404, _error(404), {})
        if parts == ["search", "jql"]:
            return self._search(query)
        issue = self.issues.get(parts[1])
        if issue is None:
            return 404, _error(404), {}
        if parts[1] in self.broken:
            return self.broken[parts[1]], _error(self.broken[parts[1]]), {}
        if parts[2:] == ["comment"]:
            return self._paged(self.comments[parts[1]], query, name="comments", last=False)
        return 200, self._shown(issue), {}

    def _agile(self, parts: list[str], query: dict[str, str]) -> Answer:
        if len(parts) == 1:
            wanted = query.get("projectKeyOrId")
            return self._paged([raw for raw in self.boards.values() if wanted in (None, raw["project"])], query)
        board = self.boards.get(parts[1])
        if board is None:
            return 404, _error(404), {}
        if board["type"] != "scrum":
            return 400, {"errorMessages": ["The board does not support sprints"]}, {}
        return self._paged(list(self.sprints.values()), query)

    def _project(self, project_id: str) -> dict[str, Any]:
        key, name = self.projects[project_id]
        return {"id": project_id, "key": key, "name": name, "projectTypeKey": "software"}

    def _shown(self, issue: dict[str, Any]) -> dict[str, Any]:
        key = issue["key"].partition("-")[0]
        project_id = next(item for item, project in self.projects.items() if project[0] == key)
        comments = self.comments[issue["id"]]
        shown = {"comments": comments[: self.comments_included], "total": len(comments), "startAt": 0}
        return {**issue, "fields": {**issue["fields"], "project": self._project(project_id), "comment": shown}}

    def _search(self, query: dict[str, str]) -> Answer:
        condition, _, order = query["jql"].partition(" ORDER BY ")
        found = re.fullmatch(r'(project|id) in \(([0-9,]+)\)(?: AND updated >= "-([0-9]+)m")?', condition)
        if found is None:
            return 400, {"errorMessages": ["The JQL query is not valid."]}, {}
        name, ids, minutes = found[1], set(found[2].split(",")), found[3]
        broken = self.broken.keys() & (ids if name == "project" or query["fields"] != "id" else set())
        if broken:
            status = self.broken[min(broken)]
            return status, _error(status), {}
        assert query["fields"] == "id" or (query["fields"].startswith("*all") and query["failFast"] == "true")
        rows = [self._shown(issue) for issue in self.issues.values() if issue["id"] not in self.unindexed]
        if name == "id":
            if not ids <= self.issues.keys():
                return 400, {"errorMessages": ["An issue does not exist for field 'id'."]}, {}
            rows = [row for row in rows if row["id"] in ids]
        else:
            rows = [row for row in rows if row["fields"]["project"]["id"] in ids]
        if minutes:
            start = self.now - timedelta(minutes=int(minutes))
            rows = [row for row in rows if datetime.fromisoformat(row["fields"]["updated"]) >= start]
        rows.sort(key=lambda row: (row["fields"][order.split()[0]] or "", int(row["id"])))
        size = min(int(query["maxResults"]), self.page_size)
        if query["fields"] == "id":
            rows = [{"id": item} for item in [*(row["id"] for row in rows), *sorted(self.ghosts)]]
            size = min(int(query["maxResults"]), 5000, self.page_size * 2)
        start_at = int(query.get("nextPageToken", "t0")[1:])
        body: dict[str, Any] = {"issues": rows[start_at : start_at + size]}
        if start_at + size < len(rows):
            body["nextPageToken"] = f"t{start_at + size}"
        return 200, body, {}

    def _paged(
        self, rows: list[dict[str, Any]], query: dict[str, str], *, name: str = "values", last: bool = True
    ) -> Answer:
        start, size = int(query.get("startAt", 0)), min(int(query["maxResults"]), self.page_size)
        body: dict[str, Any] = {name: rows[start : start + size], "startAt": start, "total": len(rows)}
        if last:
            body["isLast"] = start + size >= len(rows)
        return 200, body, {}

    def start(self) -> FakeJira:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
                sent = self.headers.get("Authorization", "").removeprefix("Basic ")
                login = base64.b64decode(sent).decode()
                with fake._lock:
                    fake.methods.add(self.command)
                    fake.calls.append((parsed.path, query))
                    fake.logins.setdefault(parsed.path, set()).add(login)
                    status, body, headers = fake.respond(parsed.path, query, login)
                encoded = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(encoded)

        port = free_port()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.base_url = f"http://127.0.0.1:{port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


def doc(*blocks: dict[str, Any]) -> dict[str, Any]:
    return {"type": "doc", "version": 1, "content": list(blocks)}


def paragraph(*parts: str | dict[str, Any]) -> dict[str, Any]:
    content = [{"type": "text", "text": part} if isinstance(part, str) else part for part in parts]
    return {"type": "paragraph", "content": content}


def _needed(path: str) -> set[str]:
    if path.endswith("/sprint"):
        return {"read:sprint:jira-software"}
    if path.startswith("/rest/agile/"):
        return {"read:board-scope:jira-software", "read:project:jira"}
    return {"read:jira-user"} if path.endswith("/myself") else {"read:jira-work"}


def _status(name: str) -> dict[str, Any]:
    return {"name": name, "statusCategory": {"key": CATEGORIES[name]}}


def _error(status: int) -> dict[str, Any]:
    return {"errorMessages": [MESSAGES.get(status, "Try again.")], "errors": {}}
