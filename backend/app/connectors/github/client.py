"""One GitHub HTTP client: reads only, conditional calls, retries, and mapped errors.

A personal access token may send 5,000 calls an hour, together with everything else that this person uses. A call
that is answered with 304 does not count (checked 31 December 2026).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.kit import runtime
from app.kit.errors import ApiError, RateLimitError
from app.kit.jobs import job_context

from .errors import is_limited, map_error, rate_limited_error, token_error, unavailable_error, wait_seconds

API_VERSION = "2026-03-10"
PAGE = "100"
# A header can carry only these. Copying a shortened token from a page gives others, such as an ellipsis.
TOKEN = re.compile(r"[!-~]+")
REDIRECTS = 3
RETRIES = 3
BACKOFF_START_SECONDS = 1.0
# A caller is waiting for the answer, so a longer wait is handed back with Retry-After instead.
LONGEST_WAIT_SECONDS = 8.0

Params = dict[str, str]

_sleep: Callable[[float], None] = time.sleep


def set_sleeper(sleeper: Callable[[float], None] | None) -> None:
    """Replace the wait between tries in tests. Pass None to wait for real again."""

    global _sleep
    _sleep = sleeper or time.sleep


@dataclass(frozen=True)
class Page:
    """One page of a list."""

    items: list[dict[str, Any]]
    next: str  # The path of the next page, or empty after the last one.
    etag: str


class GitHubClient:
    """Read calls with the token from the form."""

    def __init__(
        self, settings: dict[str, Any], *, expires_at: datetime | None = None, timeout: float = 30.0
    ) -> None:
        self._token = str(settings.get("token") or "").strip()
        self._timeout = timeout
        # When the token ends. GitHub tells it with each answer, but no longer once the token has ended.
        self.expires_at = expires_at

    def user(self) -> dict[str, Any]:
        """The owner of the token. GitHub answers this for every token that works."""

        return self._object("/user", what="account of this token")

    def repository(self, name: str) -> dict[str, Any]:
        """One repository, also by a name that it had before."""

        return self._object(f"/repos/{name}", what=f"repository {name}")

    def one(self, path: str, *, what: str) -> dict[str, Any]:
        return self._object(path, what=what)

    def page(self, path: str, params: Params | None = None, *, what: str, etag: str = "") -> Page | None:
        """One page of a list, or None when it is the same as the one that had this ``etag``.

        Follow ``next`` for more: on a large repository, GitHub refuses a page that is asked for by its number.
        """

        asked = {"per_page": PAGE, **params} if params is not None else None
        response = self._get(path, asked, what=what, etag=etag)
        if response.status_code == 304:
            return None
        items = response.json()
        if not isinstance(items, list):
            # A broken answer must not be mistaken for an empty list: stored records would look deleted.
            raise unavailable_error()
        following = response.links.get("next", {}).get("url", "")
        return Page(items, self._path(following) if following else "", response.headers.get("ETag", ""))

    def pages(self, path: str, params: Params, *, what: str) -> Iterator[Page]:
        page = self.page(path, params, what=what)
        while page is not None:
            yield page
            page = self.page(page.next, what=what) if page.next else None

    def _object(self, path: str, *, what: str) -> dict[str, Any]:
        found = self._get(path, None, what=what).json()
        if not isinstance(found, dict):
            raise unavailable_error()
        return found

    def _get(self, path: str, params: Params | None, *, what: str, etag: str = "") -> httpx.Response:
        """Send one call. Every call to GitHub goes through here, so none can change anything."""

        from app.connectors.github import API_BASE

        if not TOKEN.fullmatch(self._token):
            raise token_error(None)
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": "universal-connectors",
            "X-GitHub-Api-Version": API_VERSION,
            **({"If-None-Match": etag} if etag else {}),
        }
        for _redirect in range(REDIRECTS):
            url = f"{API_BASE}{path}"
            response = self._try(url, params, headers)
            if response.is_success or response.status_code == 304:
                if response.is_success:
                    self.expires_at = _expiry(response)
                return response
            if not response.has_redirect_location:
                break
            # A repository or issue that moved. The new address has the whole query already.
            path, params = self._path(response.headers["Location"]), None
        if response.status_code == 401:
            ended = self.expires_at is not None and self.expires_at <= runtime.now()
            raise token_error(self.expires_at if ended else None)
        raise map_error(response, what=what)

    @staticmethod
    def _path(url: str) -> str:
        """The part after the address of the API. The token must never go to another address."""

        from app.connectors.github import API_BASE

        if not url.startswith(f"{API_BASE}/"):
            raise unavailable_error()
        return url.removeprefix(API_BASE)

    def _try(self, url: str, params: Params | None, headers: dict[str, str]) -> httpx.Response:
        """Send until there is an answer that a repeat would not change."""

        attempt = 0
        while True:
            try:
                response: httpx.Response | None = httpx.get(
                    url, params=params, headers=headers, timeout=self._timeout
                )
            except httpx.HTTPError:
                response = None
            limited = response is not None and is_limited(response)
            if response is not None and not limited and not response.is_server_error:
                if not response.is_success or _is_json(response):
                    return response
            wait = BACKOFF_START_SECONDS * 2.0**attempt
            if response is not None and limited:
                wait = wait_seconds(response, runtime.now())
            if attempt >= RETRIES or wait > LONGEST_WAIT_SECONDS:
                raise _gave_up(limited=limited, wait=wait)
            _sleep(wait)
            attempt += 1


def _gave_up(*, limited: bool, wait: float) -> ApiError | RateLimitError:
    if not limited:
        return unavailable_error()
    if _in_job():
        return RateLimitError("GitHub rate-limited the sync.", retry_at=runtime.now() + timedelta(seconds=wait))
    return rate_limited_error(wait)


def _in_job() -> bool:
    try:
        job_context()
    except RuntimeError:
        return False
    return True


def _is_json(response: httpx.Response) -> bool:
    try:
        response.json()
    except ValueError:
        return False
    return True


def _expiry(response: httpx.Response) -> datetime | None:
    """When the token ends, sent as "2027-01-31 09:30:00 UTC", or with an offset such as "-0500". A token without an end has no such header."""

    text = response.headers.get("GitHub-Authentication-Token-Expiration", "")
    try:
        return datetime.strptime(text.replace("UTC", "+0000"), "%Y-%m-%d %H:%M:%S %z").astimezone(timezone.utc)
    except ValueError:
        return None
