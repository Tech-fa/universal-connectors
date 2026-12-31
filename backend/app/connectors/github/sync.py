"""GitHub sync: what changed in each list of each repository, and once a day what is gone.

Issues and both kinds of comments are read in the order of their last change, from the last change that was read.
The address of the call stays the same until something changes, so GitHub can answer 304, which is free. Reading
on from a time, and not from a page number, also gets past the 30,000th comment, where GitHub ends its pages
without saying so, unless that many changed in one second.

Pull requests cannot be listed from a time. They are read from the latest change back to the last one that was
read. Releases cannot be ordered by change, so the first page is checked, and all of them once a day.

GitHub does not report what was deleted. Once a day the lists are read in full, and a stored record that is not
where it should be is asked for by itself before it is removed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import batched
from typing import Any

from app.kit import jobs as kit_jobs
from app.kit import runtime, store
from app.kit.errors import ApiError, RateLimitError

from .client import GitHubClient, Page, Params
from .form import chosen_repositories
from .parse import (
    COMMENT_KIND,
    REVIEW_KIND,
    is_pull_request,
    parse_comment,
    parse_issue,
    parse_pull_request,
    parse_release,
    parse_repository,
    parse_review_comment,
    read_moment,
    utc,
)
from .resources import COMMENT, ISSUE, PULL_REQUEST, RELEASE, REPOSITORY
from .stored import stored_ids, stored_records

FULL_READ_EVERY = timedelta(days=1)
# A change can become visible a little after one with a later time.
OVERLAP = timedelta(minutes=2)
FIX_WAIT = timedelta(minutes=5)
BATCH = 500
WARNING = "repositories"

Record = dict[str, Any]


@dataclass(frozen=True)
class Listing:
    """One list of a repository, and how its items are stored."""

    name: str
    path: str
    resource: str
    parse: Callable[[Record, Record], Record]
    params: Params
    kind: str = ""

    def address_of(self, record: Record) -> str:
        """The path of one item under the repository."""

        if self.resource == ISSUE:
            return f"{self.path}/{record['number']}"
        return f"{self.path}/{record['id'].rpartition('-')[2]}"


ISSUES = Listing("issues", "/issues", ISSUE, parse_issue, {"state": "all"})
COMMENTS = Listing("comments", "/issues/comments", COMMENT, parse_comment, {}, COMMENT_KIND)
REVIEW_COMMENTS = Listing("review comments", "/pulls/comments", COMMENT, parse_review_comment, {}, REVIEW_KIND)
PULL_REQUESTS = Listing(
    "pull requests",
    "/pulls",
    PULL_REQUEST,
    parse_pull_request,
    {"state": "all", "sort": "updated", "direction": "desc"},
)
RELEASES = Listing("releases", "/releases", RELEASE, parse_release, {})
LISTINGS = (ISSUES, PULL_REQUESTS, COMMENTS, REVIEW_COMMENTS, RELEASES)


def run_backfill(payload: dict[str, Any]) -> dict[str, Any]:
    """The first load, and later the full resyncs that a person asks for."""

    del payload
    return _run(full=True)


def run_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """Read what changed."""

    del payload
    return _run(full=False)


def _run(*, full: bool) -> dict[str, Any]:
    integration_id = kit_jobs.job_context().integration_id
    try:
        sync = _Sync()
        problems = sync.run(full=full)
    except ApiError as exc:
        if full and exc.code == "service_unavailable":
            # A full run that uses up its tries leaves the integration in error, and nobody here can mend this.
            runtime.note_warning(integration_id, field=WARNING, message=exc.message, hint=exc.hint or "Try again.")
            raise RateLimitError(exc.message, retry_at=runtime.now() + FIX_WAIT) from exc
        raise
    if problems:
        message = " ".join(f"{name}: {' '.join(dict.fromkeys(texts))}" for name, texts in problems.items())
        runtime.note_warning(integration_id, field=WARNING, message=message, hint=" ".join(sync.hints))
    else:
        runtime.clear_warning(integration_id, field=WARNING)
    if not full and sync.position.get("full_run_open"):
        # A full run failed for good, and this sync has done its work. While that failure is the last run of its
        # kind, the integration goes back to error after each sync, so one that succeeds must follow it.
        kit_jobs.request_sync(integration_id, REPOSITORY, mode="full")
    return {"ok": True}


def turned_off(raw_repository: Record) -> set[str]:
    """The names of the lists that this repository does not have."""

    switches = {ISSUES.name: "has_issues", PULL_REQUESTS.name: "has_pull_requests"}
    return {name for name, switch in switches.items() if raw_repository.get(switch) is False}


class _Sync:
    """One run for one integration."""

    def __init__(self) -> None:
        context = kit_jobs.job_context()
        self.integration_id = context.integration_id
        self.settings = dict(context.settings)
        self.position: dict[str, Any] = kit_jobs.get_position(REPOSITORY) or {"repositories": {}}
        self.client = GitHubClient(self.settings, expires_at=read_moment(self.position.get("token_ends")))
        self.started = runtime.now()
        self.problems: dict[str, list[str]] = {}
        self.hints: dict[str, None] = {}  # Each hint once, in order.
        self.first_error: ApiError | None = None
        self.worked = False
        # Issues and pull requests can be turned off: the id of the repository, and the names of those lists.
        self.turned_off: dict[str, set[str]] = {}

    def run(self, *, full: bool) -> dict[str, list[str]]:
        """Do the sync. Returns what went wrong with single repositories."""

        if full:
            if self.position.get("loaded") and not self.position.get("full_run_open"):
                # A person asked for this. The first load, and a run that takes the place of a failed one, read
                # only what was not read yet.
                self.position["full_since"] = self.started.isoformat()
            self.position["full_run_open"] = True
            self._commit()
        self.client.user()
        self.position["token_ends"] = self.client.expires_at.isoformat() if self.client.expires_at else None
        changes, daily, silent = [], [], []
        for repository in self._sync_repositories():
            for listing in LISTINGS:
                if self._is_silent(repository, listing):
                    silent.append((repository, listing, True))
                    continue
                changes.append((repository, listing, False))
                if self._is_due(repository, listing):
                    daily.append((repository, listing, True))
        # A long read must not hold back what changed elsewhere. A silent one keeps webhooks quiet for the rest
        # of the run, so those come last.
        for repository, listing, everything in [*changes, *daily, *silent]:
            self._sync_list(repository, listing, everything=everything)
        if self.first_error is not None and not self.worked:
            raise self.first_error
        self.position["loaded"] = True
        if full:
            self.position.pop("full_run_open", None)
        self._commit()
        return self.problems

    # Repositories

    def _sync_repositories(self) -> list[Record]:
        names, wrong = chosen_repositories(self.settings)
        saved: dict[str, Any] = self.position["repositories"]
        stored = {str(item["external_id"]): item["data"] for item in stored_records(self.integration_id, REPOSITORY)}
        readable: dict[str, Record] = {}
        kept: set[str] = set()
        for word in wrong:
            self.problems[word] = ["This is not the name of a repository, such as octo-org/website."]
            self.hints["Write each repository as owner/name."] = None
        for name in names:
            try:
                raw = self.client.repository(name)
            except ApiError as exc:
                self._note(name, exc)
                named = {key for key, state in saved.items() if name in {state["name"], state["full_name"].lower()}}
                # Without an answer, the name can belong to any of them.
                kept |= stored.keys() if exc.code == "service_unavailable" else named & stored.keys()
                continue
            repository = parse_repository(raw)
            readable[repository["id"]] = repository
            self.turned_off[repository["id"]] = turned_off(raw)
            state = saved.setdefault(repository["id"], {"lists": {}})
            if state.get("full_name", repository["fullName"]) != repository["fullName"]:
                # Every record has the name in it.
                state["renamed_at"] = self.started.isoformat()
            state.update(name=name, full_name=repository["fullName"])
        kept -= readable.keys()
        if not readable:
            if self.first_error is not None:
                raise self.first_error
            raise ApiError(
                "invalid_request",
                "The form names no repository.",
                hint="Write each one as owner/name, such as octo-org/website.",
            )
        for repository_id in (stored.keys() | saved.keys()) - readable.keys() - kept:
            self._forget_repository(repository_id)
        self._commit()
        # What cannot be read now is written too, or a full resync would remove it.
        self._upsert(REPOSITORY, [*readable.values(), *(stored[key] for key in kept)])
        return list(readable.values())

    def _forget_repository(self, repository_id: str) -> None:
        for resource in (COMMENT, ISSUE, PULL_REQUEST, RELEASE):
            here = store.Filter("repositoryId", "eq", repository_id)
            self._delete(resource, stored_ids(self.integration_id, resource, here))
        self._delete(REPOSITORY, [repository_id])
        self.position["repositories"].pop(repository_id, None)

    # Lists

    def _state(self, repository: Record, listing: Listing) -> dict[str, Any]:
        lists: dict[str, Any] = self.position["repositories"][repository["id"]]["lists"]
        state: dict[str, Any] = lists.setdefault(listing.name, {})
        return state

    def _asked_at(self, repository: Record) -> datetime | None:
        """Since when everything of this repository must be read again, if so."""

        renamed = self.position["repositories"][repository["id"]].get("renamed_at")
        moments = [read_moment(text) for text in (self.position.get("full_since"), renamed) if text]
        return max((moment for moment in moments if moment), default=None)

    def _is_silent(self, repository: Record, listing: Listing) -> bool:
        """True for a first read, and for one that was asked for: what it finds is not news."""

        read_at = read_moment(self._state(repository, listing).get("read_at"))
        asked_at = self._asked_at(repository)
        return read_at is None or (asked_at is not None and read_at < asked_at)

    def _is_due(self, repository: Record, listing: Listing) -> bool:
        """True when it is time to look for what was deleted."""

        read_at = read_moment(self._state(repository, listing).get("read_at"))
        # Nobody can delete a pull request.
        return listing is not PULL_REQUESTS and read_at is not None and self.started - read_at >= FULL_READ_EVERY

    def _sync_list(self, repository: Record, listing: Listing, *, everything: bool) -> None:
        state = self._state(repository, listing)
        silent = self._is_silent(repository, listing)
        if silent:
            kit_jobs.begin_full_load()
        asked_at = self._asked_at(repository)
        if everything and ("reading" not in state or (asked_at is not None and _moment(state["reading_since"]) < asked_at)):
            # An unfinished read from before the request does not count.
            state.pop("next", None)
            state.update(reading="", reading_since=self.started.isoformat())
        off = self.turned_off[repository["id"]]
        try:
            if listing.name in off:
                self._clear(repository, listing, state)
            elif listing is PULL_REQUESTS:
                self._read_back(repository, listing, state, everything=everything)
            elif listing is RELEASES:
                self._read_releases(repository, listing, state, everything=everything)
            else:
                if silent and state.get("reached") or not everything:
                    # Before a full read too: what changed would be missing where the full read looks for it.
                    self._read_changes(repository, listing, state)
                if everything:
                    self._read_everything(repository, listing, state)
        except ApiError as exc:
            if exc.code == "integration_disconnected":
                raise
            if exc.code == "not_found" and listing is COMMENTS and off:
                # GitHub has no list of comments where nothing can be discussed.
                self._clear(repository, listing, state)
                self._finish(state, everything=everything)
                return
            if exc.code == "invalid_request":
                # The page to go on from is not valid any more.
                state.pop("next", None)
            self._note(repository["fullName"], exc)
            return
        self._finish(state, everything=everything)

    def _clear(self, repository: Record, listing: Listing, state: dict[str, Any]) -> None:
        """Remove what is stored of a list that is turned off, and start from nothing when it comes back."""

        self._delete(listing.resource, stored_ids(self.integration_id, listing.resource, *_all_of(repository, listing)))
        for key in ("next", "newest", "newest_etag"):
            state.pop(key, None)
        state.update(reached="", etag="")

    def _finish(self, state: dict[str, Any], *, everything: bool) -> None:
        self.worked = True
        if everything:
            state["read_at"] = state.pop("reading_since")
            state.pop("reading")
        self._commit()

    def _read_everything(self, repository: Record, listing: Listing, state: dict[str, Any]) -> None:
        """Read a list from its first change to its last, and remove what is gone."""

        listed: set[str] = set()
        for page, before, reached in self._walk(repository, listing, state["reading"]):
            self._save(repository, listing, page)
            listed |= {str(record["id"]) for record in self._parsed(repository, listing, page)}
            if page.next and reached == before:
                continue  # There is more of the same second.
            # The next page starts with everything of the second that this one ends in.
            self._forget_missing(repository, listing, listed, after=before, until=reached if page.next else "")
            listed.clear()
            state["reading"] = reached
            self._commit()
        if state["reading"] > state.setdefault("reached", ""):
            state.update(reached=state["reading"], etag="")

    def _read_changes(self, repository: Record, listing: Listing, state: dict[str, Any]) -> None:
        start = _back(state["reached"])
        for page, before, reached in self._walk(repository, listing, start, etag=state.get("etag", "")):
            self._save(repository, listing, page)
            if reached > state["reached"]:
                # The next sync asks from another time, so the etag of this address is of no use to it.
                state.update(reached=reached, etag="")
            elif before == start and not page.next:
                state["etag"] = page.etag
            self._commit()

    def _walk(
        self, repository: Record, listing: Listing, reached: str, *, etag: str = ""
    ) -> Iterator[tuple[Page, str, str]]:
        """Pages of a list in the order of change, each with the time it starts from and the time it reaches."""

        path = f"/repos/{repository['fullName']}{listing.path}"
        what = _what(repository, listing)
        params = {**listing.params, "sort": "updated", "direction": "asc"}
        page = self.client.page(path, _from(params, reached), what=what, etag=etag)
        while page is not None:
            before, reached = reached, max([reached, *_changed_at(page)])
            yield page, before, reached
            if not page.next:
                return
            if reached > before:
                page = self.client.page(path, _from(params, reached), what=what)
            else:
                # A whole page that changed in one second. Only its own link leads on.
                page = self.client.page(page.next, what=what)

    def _read_back(self, repository: Record, listing: Listing, state: dict[str, Any], *, everything: bool) -> None:
        """Read a list from its last change back to the last one that was read before.

        What changes meanwhile moves to the front, and the next sync finds it there.
        """

        what = _what(repository, listing)
        if "next" in state:
            page = self.client.page(state["next"], what=what)
        else:
            path = f"/repos/{repository['fullName']}{listing.path}"
            page = self.client.page(path, listing.params, what=what, etag="" if everything else state.get("etag", ""))
            if page is None:
                return
            state.update(newest=max(_changed_at(page), default=""), newest_etag=page.etag)
        stop = "" if everything else _back(state["reached"])
        while page is not None:
            self._save(repository, listing, page)
            if not page.next or min(_changed_at(page), default="") < stop:
                break
            state["next"] = page.next
            self._commit()
            page = self.client.page(page.next, what=what)
        state.pop("next", None)
        state.update(reached=state.pop("newest"), etag=state.pop("newest_etag"))

    def _read_releases(self, repository: Record, listing: Listing, state: dict[str, Any], *, everything: bool) -> None:
        path = f"/repos/{repository['fullName']}{listing.path}"
        what = _what(repository, listing)
        if not everything:
            page = self.client.page(path, listing.params, what=what, etag=state.get("etag", ""))
            if page is not None:
                self._save(repository, listing, page)
                state["etag"] = page.etag
            return
        listed: set[str] = set()
        for page in self.client.pages(path, listing.params, what=what):
            self._save(repository, listing, page)
            listed |= {str(raw["id"]) for raw in page.items}
        self._forget_missing(repository, listing, listed)
        state["etag"] = ""

    # What is gone

    def _forget_missing(
        self, repository: Record, listing: Listing, listed: set[str], *, after: str = "", until: str = ""
    ) -> None:
        """Remove stored records that are not ``listed``, from those last changed in this time."""

        filters = _all_of(repository, listing)
        if after:
            filters.append(store.Filter("updatedAt", "gte", after))
        if until:
            filters.append(store.Filter("updatedAt", "lt", until))
        stored = [item["data"] for item in stored_records(self.integration_id, listing.resource, *filters)]
        for record in stored:
            if record["id"] not in listed:
                self._check(repository, listing, record)

    def _check(self, repository: Record, listing: Listing, record: Record) -> None:
        """Ask for the record itself: it can be missing from a page because it changed a moment ago.

        The result is stored at once, so a run that goes on after a limit does not ask again.
        """

        path = f"/repos/{repository['fullName']}{listing.address_of(record)}"
        found: Record = {}
        try:
            found = self.client.one(path, what=_what(repository, listing))
        except ApiError as exc:
            if exc.code == "integration_disconnected":
                raise
            if exc.code != "not_found":
                return
        # An issue that was transferred leads to the new one, which has another id.
        is_there = str(found.get("id")) == record["id"].rpartition("-")[2]
        if is_there and not (listing is ISSUES and is_pull_request(found)):
            self._upsert(listing.resource, [listing.parse(found, repository)])
        else:
            self._delete(listing.resource, [record["id"]])

    # The store

    def _parsed(self, repository: Record, listing: Listing, page: Page) -> list[Record]:
        return [
            listing.parse(raw, repository) for raw in page.items if listing is not ISSUES or not is_pull_request(raw)
        ]

    def _save(self, repository: Record, listing: Listing, page: Page) -> None:
        self._upsert(listing.resource, self._parsed(repository, listing, page))
        if listing is ISSUES:
            # An issue can be turned into a pull request, and keeps its id.
            self._delete(ISSUE, [str(raw["id"]) for raw in page.items if is_pull_request(raw)])

    def _upsert(self, resource: str, records: Iterable[Record]) -> None:
        for batch in batched(records, BATCH):
            store.upsert_many(self.integration_id, resource, [_item(record) for record in batch])

    def _delete(self, resource: str, ids: Iterable[str]) -> None:
        for batch in batched(ids, BATCH):
            store.soft_delete_many(self.integration_id, resource, list(batch))

    def _commit(self) -> None:
        kit_jobs.commit_progress(self.position, resource=REPOSITORY)

    def _note(self, name: str, error: ApiError) -> None:
        self.first_error = self.first_error or error
        self.problems.setdefault(name, []).append(error.message)
        self.hints[error.hint or "Try again."] = None


def _item(record: Record) -> dict[str, Any]:
    return {
        "external_id": record["id"],
        "data": record,
        "provider_updated_at": read_moment(record.get("updatedAt")),
    }


def _all_of(repository: Record, listing: Listing) -> list[store.Filter]:
    """The stored records of one list of one repository."""

    filters = [store.Filter("repositoryId", "eq", repository["id"])]
    if listing.kind:
        filters.append(store.Filter("kind", "eq", listing.kind))
    return filters


def _what(repository: Record, listing: Listing) -> str:
    return f"{listing.name} of {repository['fullName']}"


def _changed_at(page: Page) -> list[str]:
    # Every time has the same form and is in UTC, so their order as text is their order in time.
    return [text for raw in page.items if (text := utc(raw.get("updated_at")))]


def _from(params: Params, since: str) -> Params:
    return {**params, "since": since.replace("+00:00", "Z")} if since else params


def _back(reached: str) -> str:
    return (_moment(reached) - OVERLAP).isoformat() if reached else ""


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text)
