"""One QuickBooks HTTP client: reads only, token refresh, retries, and mapped errors.

Intuit's only accounting permission also allows changes, so this client is what keeps the connector
from making any: every call goes through ``_get``, which can send nothing but a GET.

QuickBooks allows 500 calls a minute for each company and 10 a second for each app and company, and
an app without a paid plan gets 500,000 read calls a month (checked 30 December 2026). A sync without
changes is one call, so the client only reacts: it hands back the wait QuickBooks asks for.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx

from app.kit import oauth, runtime
from app.kit.errors import ApiError, RateLimitError
from app.kit.jobs import job_context

from .company import company_id, environment
from .entities import Entity
from .errors import (
    find_fault,
    is_limited,
    is_unavailable,
    map_error,
    rate_limited_error,
    refused_error,
    retry_after_seconds,
    unavailable_error,
)
from .parse import read_moment

MINOR_VERSION = "75"
PAGE = 500
# QuickBooks returns at most this many objects in one answer about changes, and does not say when it left some out.
MOST_CHANGES = 1000
RETRIES = 3
BACKOFF_START_SECONDS = 1.0
# A caller is waiting for the answer, so a longer wait is handed back with Retry-After instead.
LONGEST_WAIT_SECONDS = 8.0

_sleep: Callable[[float], None] = time.sleep


def set_sleeper(sleeper: Callable[[float], None] | None) -> None:
    """Replace the wait between tries in tests. Pass None to wait for real again."""

    global _sleep
    _sleep = sleeper or time.sleep


@dataclass(frozen=True)
class Page:
    """Some records, and the time at QuickBooks when they were read."""

    records: list[dict[str, Any]]
    read_at: datetime


@dataclass(frozen=True)
class Changes:
    """Changed records by entity name, and the time at QuickBooks when they were read."""

    records: dict[str, list[dict[str, Any]]]
    read_at: datetime

    @property
    def complete(self) -> bool:
        return sum(len(found) for found in self.records.values()) < MOST_CHANGES


class QuickBooksClient:
    """Read calls for the integration that is bound now."""

    # QuickBooks itself gives up after 45 seconds.
    def __init__(self, settings: dict[str, Any], *, timeout: float = 60.0) -> None:
        self._company = company_id(settings)
        self._environment = environment(settings)
        self._timeout = timeout

    def company_info(self) -> dict[str, Any]:
        info = self._get(f"/companyinfo/{self._company}", what="company with this ID").get("CompanyInfo")
        if not isinstance(info, dict):
            raise unavailable_error()
        return info

    def list_page(self, entity: Entity, *, start: int) -> Page:
        """Records in order of id, from position ``start``, which counts from 1."""

        return self._query(entity, [], f" ORDERBY Id STARTPOSITION {start} MAXRESULTS {PAGE}")

    def find(self, entity: Entity, ids: Iterable[str]) -> Page:
        """The records with these ids that still exist."""

        wanted = ", ".join(f"'{item}'" for item in ids)
        return self._query(entity, [f"Id IN ({wanted})"], f" MAXRESULTS {PAGE}")

    def changes(self, entities: Iterable[Entity], *, since: datetime) -> Changes:
        """What changed since then. A deleted record has only an id and the status Deleted."""

        names = [entity.name for entity in entities]
        answer = self._get(
            "/cdc",
            params={"entities": ",".join(names), "changedSince": since.isoformat(timespec="seconds")},
            what="list of changes",
        )
        found: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
        groups = answer.get("CDCResponse")
        if not isinstance(groups, list):
            raise unavailable_error()
        for group in groups:
            for part in group.get("QueryResponse") or []:
                for name in names:
                    found[name] += part.get(name) or []
        return Changes(found, _read_at(answer))

    def read_one(self, entity: Entity, record_id: str) -> dict[str, Any]:
        what = f"{entity.name.lower()} {record_id}"
        found = self._get(f"/{entity.name.lower()}/{record_id}", what=what).get(entity.name)
        if not isinstance(found, dict):
            raise unavailable_error()
        if is_deleted(found):
            raise ApiError("not_found", f"The {what} was deleted.", hint="Look for another one.")
        return found

    def _query(self, entity: Entity, where: list[str], rest: str) -> Page:
        if entity.is_list:
            where = ["Active IN (true, false)", *where]
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        statement = f"SELECT * FROM {entity.name}{clause}{rest}"
        answer = self._get("/query", params={"query": statement}, what=f"list of {entity.name} records")
        result = answer.get("QueryResponse")
        if not isinstance(result, dict):
            # An empty list must not be mistaken for a broken answer: records would look deleted.
            raise unavailable_error()
        return Page(list(result.get(entity.name) or []), _read_at(answer))

    def _get(self, path: str, *, what: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        refreshed = False
        attempt = 0
        while True:
            token = oauth.access_token()
            try:
                response: httpx.Response | None = self._send_get(path, token, params or {})
            except httpx.HTTPError:
                response = None
            payload = _json_object(response)
            fault = find_fault(payload)
            if response is not None and response.status_code < 400 and payload is not None and fault is None:
                return payload
            if response is not None and response.status_code == 401:
                if refreshed:
                    # The grant still works, because it gave a new token. The company does not.
                    raise refused_error(self._company)
                refreshed = True
                oauth.refresh()
                continue
            limited = response is not None and is_limited(response.status_code, fault)
            broken = response is None or payload is None and response.status_code < 400
            if response is not None and not limited and not broken and not is_unavailable(response.status_code, fault):
                raise map_error(response.status_code, fault, company=self._company, what=what)
            wait = BACKOFF_START_SECONDS * 2.0**attempt
            if response is not None and limited:
                wait = retry_after_seconds(response)
            if attempt >= RETRIES or wait > LONGEST_WAIT_SECONDS:
                raise _gave_up(limited=limited, wait=wait)
            _sleep(wait)
            attempt += 1

    def _send_get(self, path: str, token: str, params: dict[str, str]) -> httpx.Response:
        from app.connectors.quickbooks import API_BASES

        return httpx.get(
            f"{API_BASES[self._environment]}/v3/company/{self._company}{path}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            params={**params, "minorversion": MINOR_VERSION},
            timeout=self._timeout,
        )


def is_deleted(raw: dict[str, Any]) -> bool:
    return raw.get("status") == "Deleted"


def _gave_up(*, limited: bool, wait: float) -> ApiError | RateLimitError:
    if not limited:
        return unavailable_error()
    if _in_job():
        return RateLimitError(
            "QuickBooks rate-limited the sync.", retry_at=runtime.now() + timedelta(seconds=wait)
        )
    return rate_limited_error(wait)


def _in_job() -> bool:
    try:
        job_context()
    except RuntimeError:
        return False
    return True


def _json_object(response: httpx.Response | None) -> dict[str, Any] | None:
    try:
        payload = response.json() if response is not None else None
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _read_at(answer: dict[str, Any]) -> datetime:
    # QuickBooks' own clock, so a wrong clock on this machine does not hide a change.
    return read_moment(answer.get("time")) or runtime.now()
