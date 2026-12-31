"""A small GitHub that a test can change.

It keeps the rules that the connector depends on, seen in the real API on 31 December 2026: pull requests are also
listed as issues with another id, ``since`` keeps what changed at that moment or later, comments end after a
number of pages without a word, the next page is only known from the ``Link`` header, an equal answer is a 304,
limits are a 403 or 429, and a list that is turned off is empty or a 404.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from conftest import free_port

Answer = tuple[int, Any, dict[str, str]]
TOKEN = "github-token-uc160"
WEB, OPS = "octo-org/website", "octo-org/ops"
MESSAGES = {401: "Bad credentials", 404: "Not Found", 410: "This issue was deleted"}
NEEDED = {"issues": "issues=read", "pulls": "pull_requests=read", "releases": "contents=read"}


class FakeGitHub:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.token = TOKEN
        self.expires: datetime | None = None
        self.repositories: dict[str, dict[str, Any]] = {}
        # Lists by repository id and name, and items by their id on GitHub.
        self.items: dict[tuple[int, str], dict[int, dict[str, Any]]] = {}
        self.renamed: dict[str, str] = {}
        self.transferred: dict[tuple[int, int], str] = {}
        self.forbidden: set[str] = set()
        self.page_size = 100
        self.most_pages = 300
        # Paths and queries of all calls, and how many of them used up the limit.
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.methods: set[str] = set()
        self.tokens: set[str] = set()
        self.counted = 0
        self.calls_left: int | None = None
        self.answers: list[tuple[str, Answer]] = []
        self.broken: dict[str, int] = {}
        self.before_answer: Any = None
        self._ids = 900000
        self._lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self.base_url = ""
        self.add_repository(100, WEB)
        self.add_repository(200, OPS)

    # What a person does

    def time(self) -> str:
        return self.now.strftime("%Y-%m-%dT%H:%M:%SZ")

    def add_repository(self, repository_id: int, name: str, **more: Any) -> None:
        self.repositories[name] = {
            "id": repository_id,
            "full_name": name,
            "private": True,
            "visibility": "private",
            "description": None,
            "default_branch": "main",
            "topics": [],
            "archived": False,
            "has_issues": True,
            "has_pull_requests": True,
            "html_url": f"https://github.com/{name}",
            **more,
        }

    def rename(self, name: str, new: str) -> None:
        self.repositories[new] = {**self.repositories.pop(name), "full_name": new}
        self.renamed[name] = new

    def add_issue(self, number: int, title: str = "An issue", repository: str = WEB, **fields: Any) -> dict[str, Any]:
        made = {
            "id": self._repository_id(repository) * 100 + number,
            "number": number,
            "title": title,
            "body": None,
            "state": "open",
            "user": {"login": "Octocat"},
            "labels": [],
            "assignees": [],
            "milestone": None,
            "created_at": self.time(),
            "updated_at": self.time(),
            "closed_at": None,
            **fields,
        }
        self._list(repository, "issues")[made["id"]] = made
        return made

    def add_pull_request(
        self, number: int, title: str = "A change", repository: str = WEB, **fields: Any
    ) -> dict[str, Any]:
        """A pull request is in two lists, with an id in each."""

        old = self._list(repository, "issues").get(self._repository_id(repository) * 100 + number, {})
        started = {"created_at": old["created_at"]} if old else {}
        made = {
            **self.add_issue(number, title, repository, pull_request={"url": "..."}, **started),
            "id": self._repository_id(repository) * 1000 + number,
            "draft": False,
            "merged_at": None,
            "requested_reviewers": [],
            "head": {"ref": "fix"},
            "base": {"ref": "main"},
            **fields,
        }
        del made["pull_request"]
        self._list(repository, "pulls")[made["id"]] = made
        return made

    def comment(
        self, number: int, body: str, repository: str = WEB, *, review: bool = False, **more: Any
    ) -> dict[str, Any]:
        self._ids += 1
        api = f"https://api.github.com/repos/{repository}"
        parent = {"pull_request_url": f"{api}/pulls/{number}", "path": "shop.py"}
        made = {
            "id": self._ids,
            "body": body,
            "user": {"login": "Hubot"},
            "html_url": f"https://github.com/{repository}/issues/{number}#issuecomment-{self._ids}",
            "created_at": self.time(),
            "updated_at": self.time(),
            **(parent if review else {"issue_url": f"{api}/issues/{number}"}),
            **more,
        }
        self._list(repository, "pulls/comments" if review else "issues/comments")[made["id"]] = made
        for name in ("issues", "pulls"):
            for item in self._list(repository, name).values():
                if item["number"] == number:
                    item["updated_at"] = self.time()
        return made

    def add_release(self, tag: str, repository: str = WEB, **more: Any) -> dict[str, Any]:
        self._ids += 1
        made = {
            "id": self._ids,
            "tag_name": tag,
            "name": None,
            "body": None,
            "author": {"login": "Octocat"},
            "draft": False,
            "prerelease": False,
            "html_url": f"https://github.com/{repository}/releases/tag/{tag}",
            "created_at": self.time(),
            "published_at": self.time(),
            **more,
        }
        self._list(repository, "releases")[made["id"]] = made
        return made

    def change(self, item: dict[str, Any], **fields: Any) -> None:
        """Change an issue, comment or pull request. A pull request changes in both of its lists."""

        item.update(fields, updated_at=self.time())
        if "head" in item:
            repository_id = item["id"] // 1000
            self.items[repository_id, "issues"][repository_id * 100 + item["number"]]["updated_at"] = self.time()

    def remove(self, item: dict[str, Any]) -> None:
        for items in self.items.values():
            items.pop(item["id"], None)

    def transfer(self, number: int, repository: str, to: str) -> None:
        """Move an issue. It gets another id and number, and its old address leads to the new one."""

        old = next(item for item in self._list(repository, "issues").values() if item["number"] == number)
        self.remove(old)
        self.add_issue(number + 500, old["title"], to)
        self.transferred[self._repository_id(repository), number] = f"/repos/{to}/issues/{number + 500}"

    def answer(self, match: str, status: int, body: Any = None, headers: dict[str, str] | None = None) -> None:
        """Give this answer once, to the next call with ``match`` in its path."""

        self.answers.append((match, (status, _error(status) if body is None else body, headers or {})))

    def paths(self, text: str = "") -> list[str]:
        return [path for path, _query in self.calls if text in path]

    # The API

    def respond(self, path: str, query: dict[str, str], token: str) -> Answer:
        if self.before_answer is not None:
            self.before_answer(path)
        for index, (match, answer) in enumerate(self.answers):
            if match in path:
                del self.answers[index]
                return answer
        if token != self.token or (self.expires is not None and self.expires <= self.now):
            return 401, _error(401), {}
        if self.calls_left == 0:
            reset = int((self.now + timedelta(minutes=30)).timestamp())
            limited = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)}
            return 403, {"message": "API rate limit exceeded for user ID 1."}, limited
        ends = {}
        if self.expires is not None:
            ends = {"GitHub-Authentication-Token-Expiration": self.expires.strftime("%Y-%m-%d %H:%M:%S UTC")}
        status, body, headers = self._read(path, query)
        return status, body, {**headers, **ends}

    def _read(self, path: str, query: dict[str, str]) -> Answer:
        if path == "/user":
            return 200, {"login": "octocat"}, {}
        parts = path.strip("/").split("/")
        name = "/".join(parts[1:3])
        rest = parts[3:]
        if parts[0] == "repositories":
            found = next((key for key, raw in self.repositories.items() if str(raw["id"]) == parts[1]), None)
            name, rest = found or "", parts[2:]
        elif new := next((new for old, new in self.renamed.items() if old.lower() == name.lower()), None):
            repository_id = self.repositories[new]["id"]
            tail = "/".join([f"{self.base_url}/repositories/{repository_id}", *rest])
            return 301, {"message": "Moved Permanently"}, {"Location": f"{tail}?{urlencode(query)}".rstrip("?")}
        raw = next((raw for key, raw in self.repositories.items() if key.lower() == name.lower()), None)
        for text, status in self.broken.items():
            if text in path:
                return status, _error(status), {}
        if raw is None:
            return 404, _error(404), {}
        if not rest:
            return 200, raw, {}
        return self._read_list(raw, rest, path, query)

    def _read_list(self, raw: dict[str, Any], rest: list[str], path: str, query: dict[str, str]) -> Answer:
        if rest[0] in self.forbidden and raw["private"]:
            message = {"message": "Resource not accessible by personal access token"}
            return 403, message, {"X-Accepted-GitHub-Permissions": NEEDED[rest[0]]}
        nothing_on = not raw["has_issues"] and not raw["has_pull_requests"]
        name = "/".join(part for part in rest if not part.isdigit())
        numbers = [int(part) for part in rest if part.isdigit()]
        if (name == "issues/comments" and nothing_on) or (name == "pulls" and not raw["has_pull_requests"]):
            return 404, _error(404), {}
        items = self._list(raw["full_name"], name)
        if numbers and name in {"issues", "pulls"}:
            moved = self.transferred.get((raw["id"], numbers[0]))
            if moved:
                return 301, {"message": "Moved Permanently"}, {"Location": f"{self.base_url}{moved}"}
            found = next((item for item in items.values() if item["number"] == numbers[0]), None)
            return (200, self._shown(raw, found), {}) if found else (410, _error(410), {})
        if numbers and rest[-1].isdigit():
            return (200, items[numbers[0]], {}) if numbers[0] in items else (404, _error(404), {})
        rows = list(items.values())
        if numbers:  # The comments of one issue or pull request.
            parent = f"/{numbers[0]}"
            rows = [row for row in rows if (row.get("issue_url") or row["pull_request_url"]).endswith(parent)]
        if name == "issues" and not raw["has_issues"]:
            rows = []
        return self._page(raw, name, rows, path, query)

    def _page(
        self, raw: dict[str, Any], name: str, rows: list[dict[str, Any]], path: str, query: dict[str, str]
    ) -> Answer:
        if name in {"issues", "pulls"} and query.get("state") != "all":
            rows = [row for row in rows if row["state"] == "open"]
        if name == "pulls" and "since" in query:
            raise AssertionError("GitHub ignores since for pull requests")
        rows = [row for row in rows if row.get("updated_at", "") >= query.get("since", "")]
        order = f"{query.get('sort', 'created')}_at"
        down = query.get("direction", "desc" if name in {"issues", "pulls"} else "asc") == "desc"
        rows.sort(key=lambda row: (row[order], row["id"]), reverse=down)
        size = min(int(query["per_page"]), self.page_size)
        number = int(query.get("page", 1))
        shown = [self._shown(raw, row) for row in rows[(number - 1) * size : number * size]]
        ends = name.endswith("comments") and number >= self.most_pages
        headers = {}
        if len(rows) > number * size and not ends:
            following = urlencode({**query, "page": number + 1})
            tail = path.split("/", 4 if path.startswith("/repos/") else 3)[-1]
            address = f"{self.base_url}/repositories/{raw['id']}/{tail}?{following}"
            headers["Link"] = f'<{address}>; rel="next"'
        return 200, shown, headers

    def _shown(self, raw: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        if "number" not in item:
            return item
        kind = "pull" if "head" in item or "pull_request" in item else "issues"
        return {
            **item,
            "html_url": f"https://github.com/{raw['full_name']}/{kind}/{item['number']}",
            "repository_url": f"https://api.github.com/repos/{raw['full_name']}",
        }

    def _repository_id(self, name: str) -> int:
        repository_id: int = self.repositories[name]["id"]
        return repository_id

    def _list(self, repository: str, name: str) -> dict[int, dict[str, Any]]:
        return self.items.setdefault((self._repository_id(repository), name), {})

    # The server

    def start(self) -> FakeGitHub:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def date_time_string(self, timestamp: float | None = None) -> str:
                return fake.now.strftime("%a, %d %b %Y %H:%M:%S GMT")

            def handle_any(self) -> None:
                parsed = urlsplit(self.path)
                query = dict(parse_qsl(parsed.query))
                token = str(self.headers.get("Authorization") or "").removeprefix("Bearer ")
                with fake._lock:
                    fake.methods.add(self.command)
                    fake.calls.append((parsed.path, query))
                    fake.tokens.add(token)
                    status, body, headers = fake.respond(parsed.path, query, token)
                    encoded = body if isinstance(body, bytes) else json.dumps(body).encode()
                    if status == 200:
                        address = f"{self.path}{token}".encode()
                        etag = f'W/"{hashlib.sha256(address + encoded).hexdigest()}"'
                        headers = {**headers, "ETag": etag}
                        if self.headers.get("If-None-Match") == etag:
                            status, encoded = 304, b""
                    if status != 304:
                        fake.counted += 1
                        if fake.calls_left:
                            fake.calls_left -= 1
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(encoded)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

        port = free_port()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.base_url = f"http://127.0.0.1:{port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


def _error(status: int) -> dict[str, Any]:
    return {"message": MESSAGES.get(status, "Server Error"), "documentation_url": "https://docs.github.com/rest"}
