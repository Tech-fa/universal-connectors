"""Jira sync: projects, sprints, changed issues with their comments, and a regular check of what is gone.

Jira can say which issues changed, but not which were deleted or moved out of reach. So once an hour the sync
asks for the ids of all issues, which is one call for 5,000 of them, and compares them with the stored ones.
A full read works from the same list: it reads the issues in order of id, so it can stop and go on.

One thing that Jira cannot answer must not stop the rest: an issue that fails is read again in the next sync, and
is named in a warning on the integration until then.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import batched
from typing import Any

from app.kit import jobs as kit_jobs
from app.kit import runtime, store
from app.kit.errors import ApiError, RateLimitError

from .client import ISSUE_PAGE, JiraClient, is_refusal
from .form import chosen_keys
from .parse import Fields, included_comments, parse_comment, parse_issue, parse_project, parse_sprint, read_moment
from .resources import COMMENT, ISSUE, PROJECT, SLUG, SPRINT
from .stored import stored_ids, stored_records

CHECK_EVERY = timedelta(hours=1)
# With more boards than this, sprints are read with the hourly check, because each board takes a call.
MANY_BOARDS = 100
# A full read that stopped longer ago than this starts again. A run that only waited goes on much sooner.
GOES_ON_WITHIN = timedelta(minutes=15)
# A first load that waited for a rate limit does not repeat a full read that the schedule finished meanwhile.
JUST_READ = timedelta(minutes=5)
FIX_WAIT = timedelta(minutes=5)
# So many failures and no success mean that Jira is down, and not that a few issues cannot be read.
FAILURES = 3
BATCH = 500
ACCOUNT_ERRORS = frozenset({"integration_disconnected", "provider_scope_missing", "invalid_request"})
WARNING = "projects"


def run_backfill(payload: dict[str, Any]) -> dict[str, Any]:
    """Read every issue again."""

    del payload
    return _run(full=True)


def run_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """Read what changed."""

    del payload
    return _run(full=False)


def _run(*, full: bool) -> dict[str, Any]:
    integration_id = kit_jobs.job_context().integration_id
    try:
        warning = _Sync().run(full=full)
    except ApiError as exc:
        if _must_wait(exc, integration_id):
            # A first load that used up its tries would leave the integration in error, also after the token
            # is corrected or Jira answers again.
            runtime.note_warning(integration_id, field=WARNING, message=exc.message, hint=exc.hint or "Try again.")
            raise RateLimitError(exc.message, retry_at=runtime.now() + FIX_WAIT) from exc
        raise
    if warning:
        runtime.note_warning(integration_id, field=WARNING, message=warning, hint="Look at it in Jira.")
    else:
        runtime.clear_warning(integration_id, field=WARNING)
    return {"ok": True}


def _must_wait(error: ApiError, integration_id: Any) -> bool:
    """True when nothing was loaded yet, and Jira is down or the form is known to be wrong.

    A token that is refused after its connection test passed is a failure that the integration must show.
    """

    for item in runtime.list_integrations(SLUG):
        if item.id == integration_id and item.last_sync_at is None:
            test_failed = (item.last_test or {}).get("ok") is False
            return error.code == "service_unavailable" or (error.code in ACCOUNT_ERRORS and test_failed)
    return False


class _Sync:
    """One run for one integration."""

    def __init__(self) -> None:
        context = kit_jobs.job_context()
        self.integration_id = context.integration_id
        self.settings = dict(context.settings)
        self.client = JiraClient(self.settings)
        self.started = runtime.now()
        self.projects: dict[str, str] = {}
        self.missing_keys: list[str] = []
        self.failed: set[str] = set()

    def run(self, *, full: bool) -> str:
        """Do the sync. Returns a warning for the integration, or an empty text."""

        # Without this, a token that Jira ignores could make every record look deleted.
        self.client.myself()
        saved = self._saved()
        renamed = self._sync_projects()
        reach_differs = saved.get("projects") != sorted(self.projects)
        check = reach_differs or self._is_older(saved.get("checked_at"), CHECK_EVERY)
        self.fields = Fields(self.client.fields())
        self._sync_sprints(check=check)

        reading = None if renamed else saved.get("reading")
        if full and reading and self._is_older(reading["at"], GOES_ON_WITHIN):
            reading = None
        if full and not reading and not reach_differs and not self._is_older(saved.get("full_read_at"), JUST_READ):
            self._commit(**{key: value for key, value in saved.items() if key not in {"site", "full_read_at"}})
            self.failed = set(saved["failed"])
        elif full or reading or renamed or not saved.get("since"):
            self._read_everything(reading or self._new_reading(first_load=full), full=full)
        else:
            self._read_changes(saved, check=check)
        return self._warning()

    def _saved(self) -> dict[str, Any]:
        saved: dict[str, Any] = kit_jobs.get_position(PROJECT) or {}
        if saved and saved.get("site") != self.client.site:
            # The ids of another site mean other things.
            kit_jobs.begin_full_load()
            for resource in (COMMENT, ISSUE, SPRINT, PROJECT):
                self._delete(resource, stored_ids(self.integration_id, resource))
            return {}
        return saved

    def _commit(self, **position: Any) -> None:
        kit_jobs.commit_progress({"site": self.client.site, **position}, resource=PROJECT)

    def _is_older(self, moment: str | None, span: timedelta) -> bool:
        return moment is None or self.started - _moment(moment) >= span

    def _warning(self) -> str:
        texts = []
        if self.missing_keys:
            texts.append(f"This account sees no project with the key {', '.join(self.missing_keys)}.")
        if self.failed:
            some = ", ".join(sorted(self.failed, key=int)[:5])
            texts.append(f"Jira could not answer for {len(self.failed)} of the issues, such as the id {some}.")
        return " ".join(texts)

    # Projects and sprints

    def _sync_projects(self) -> bool:
        """Save the projects. Returns whether one has a new key, which changes the key of every issue in it."""

        before = {
            str(item["external_id"]): item["data"]["key"] for item in stored_records(self.integration_id, PROJECT)
        }
        projects = [parse_project(raw, site=self.client.site) for raw in self._raw_projects(before.keys())]
        if not projects:
            raise ApiError(
                "provider_scope_missing",
                "This account sees none of the projects to sync.",
                hint="Check the project keys on the form, and that the account may browse the projects in Jira.",
            )
        self.projects = {project["id"]: project["key"] for project in projects}
        renamed = any(before.get(project_id, key) != key for project_id, key in self.projects.items())
        if renamed:
            # The full read comes before the new key is stored, so that a run that stops does not forget it.
            self._commit(reading=self._new_reading(first_load=False))
        self._upsert(PROJECT, projects)
        self._delete(PROJECT, before.keys() - self.projects.keys())
        return renamed

    def _raw_projects(self, stored: Iterable[str]) -> list[dict[str, Any]]:
        keys = chosen_keys(self.settings)
        if keys:
            found = {key: self.client.project(key) for key in keys}
            self.missing_keys = [key for key, raw in found.items() if raw is None]
            return [raw for raw in found.values() if raw is not None]
        listed = self.client.projects()
        # A project can slip off the list when another one is deleted between two pages of it.
        unlisted = set(stored) - {str(raw["id"]) for raw in listed}
        return listed + [raw for raw in map(self.client.project, sorted(unlisted)) if raw is not None]

    def _sync_sprints(self, *, check: bool) -> None:
        """Save the sprints. What Jira does not answer for now stays as it is stored."""

        chosen: list[str | None] = [*self.projects] if chosen_keys(self.settings) else [None]
        sprints: dict[str, dict[str, Any]] = {}
        complete = True
        try:
            boards = {str(raw["id"]): raw for project_id in chosen for raw in self.client.boards(project_id)}
        except ApiError as exc:
            if not _is_partial(exc):
                raise
            return
        if len(boards) > MANY_BOARDS and not check:
            return
        names = {board_id: str(raw.get("name") or "") for board_id, raw in boards.items()}
        for board_id, raw_board in boards.items():
            if raw_board.get("type") == "kanban":
                continue
            try:
                found = [parse_sprint(raw, names) for raw in self.client.sprints(board_id)]
            except ApiError as exc:
                if not _is_partial(exc):
                    raise
                complete = False
                continue
            sprints.update({sprint["id"]: sprint for sprint in found})
        self._upsert(SPRINT, sprints.values())
        if complete:
            self._delete(SPRINT, stored_ids(self.integration_id, SPRINT) - sprints.keys())

    # Issues

    def _new_reading(self, *, first_load: bool) -> dict[str, Any]:
        now = self.started.isoformat()
        return {"since": now, "at": now, "reached": 0, "failed": [], "first_load": first_load}

    def _read_everything(self, reading: dict[str, Any], *, full: bool) -> None:
        kit_jobs.begin_full_load()
        self._commit(reading=reading)
        self.failed = set(reading["failed"])
        listed = self._listed()
        self._forget_missing(listed)
        for ids in batched(sorted(int(item) for item in listed if int(item) > reading["reached"]), ISSUE_PAGE):
            self._read_issues([str(item) for item in ids])
            progress = {"reached": ids[-1], "at": runtime.now().isoformat(), "failed": sorted(self.failed)}
            self._commit(reading={**reading, **progress})
        done = {
            "since": reading["since"],
            "checked_at": self.started.isoformat(),
            "projects": sorted(self.projects),
            "failed": sorted(self.failed),
        }
        if reading["first_load"] and not full:
            done["full_read_at"] = runtime.now().isoformat()
        self._commit(**done)

    def _read_changes(self, saved: dict[str, Any], *, check: bool) -> None:
        changed, _refused = self.client.issue_ids(self.projects, since=_moment(saved["since"]))
        wanted = changed | set(saved["failed"])
        if check:
            listed = self._listed()
            self._forget_missing(listed)
            wanted |= listed - stored_ids(self.integration_id, ISSUE)
        for ids in batched(sorted(wanted, key=int), ISSUE_PAGE):
            self._read_issues(list(ids))
        self._commit(
            since=self.started.isoformat(),
            checked_at=self.started.isoformat() if check else saved["checked_at"],
            projects=sorted(self.projects),
            failed=sorted(self.failed),
        )

    def _listed(self) -> set[str]:
        """The ids of every issue. Projects that Jira does not let this account search count as out of reach."""

        listed, refused = self.client.issue_ids(self.projects)
        if refused == self.projects.keys():
            raise ApiError(
                "provider_scope_missing",
                "Jira does not let this account search the projects to sync.",
                hint="Give the account the permission to browse the projects.",
            )
        for project_id in refused:
            del self.projects[project_id]
        return listed

    def _forget_missing(self, listed: set[str]) -> None:
        gone = [
            str(item["external_id"])
            for item in stored_records(self.integration_id, ISSUE)
            if item["external_id"] not in listed
            and (item["data"]["projectId"] not in self.projects or self._is_gone(str(item["external_id"])))
        ]
        for ids in batched(gone, BATCH):
            of_these = store.Filter("issueId", "in", ",".join(ids))
            self._delete(COMMENT, stored_ids(self.integration_id, COMMENT, of_these))
            self._delete(ISSUE, ids)

    def _is_gone(self, issue_id: str) -> bool:
        """Ask for the issue itself: the search can miss one that was just made or changed."""

        try:
            values = self.client.issue(issue_id, fields="project,softArchived", complete=False).get("fields") or {}
        except ApiError as exc:
            if exc.code == "not_found":
                return True
            if not _is_partial(exc):
                raise
            return False
        project_id = str((values.get("project") or {}).get("id") or "")
        return bool(values.get("softArchived")) or (project_id != "" and project_id not in self.projects)

    def _read_issues(self, ids: list[str]) -> None:
        """Read issues together, or one by one when Jira refuses that because of one of them."""

        try:
            for page in self.client.issues(ids):
                self._save_issues(page)
            return
        except ApiError as exc:
            if not _is_partial(exc) and exc.code != "invalid_request":
                raise
        read, failed = 0, set()
        for issue_id in ids:
            try:
                raw = self.client.issue(issue_id, complete=False)
                self._save_issues([raw])
                read += 1
            except ApiError as exc:
                if exc.code == "not_found":
                    continue  # It was deleted since it was listed.
                if not _is_partial(exc) and exc.code != "invalid_request":
                    raise
                failed.add(issue_id)
                if not read and len(failed) == FAILURES:
                    raise
        self.failed |= failed

    def _save_issues(self, raw_issues: list[dict[str, Any]]) -> None:
        """Save issues with their comments, and remove the comments that are gone."""

        issues, comments = [], []
        for raw in raw_issues:
            issue = parse_issue(raw, self.fields, site=self.client.site)
            if issue["projectId"] not in self.projects:
                continue  # It moved away since it was listed.
            issues.append(issue)
            comments += [parse_comment(item, issue) for item in self._comments(raw)]
        if not issues:
            return
        of_these = store.Filter("issueId", "in", ",".join(issue["id"] for issue in issues))
        before = stored_ids(self.integration_id, COMMENT, of_these)
        self._upsert(ISSUE, issues)
        self._upsert(COMMENT, comments)
        self._delete(COMMENT, before - {comment["id"] for comment in comments})

    def _comments(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        found = included_comments(raw)
        if found is not None:
            return found
        try:
            return self.client.comments(str(raw["id"]))
        except ApiError as exc:
            if exc.code != "not_found":
                raise
            return []  # The issue was deleted since it was listed.

    # The store

    def _upsert(self, resource: str, records: Iterable[dict[str, Any]]) -> None:
        for batch in batched(records, BATCH):
            store.upsert_many(self.integration_id, resource, [_item(record) for record in batch])

    def _delete(self, resource: str, ids: Iterable[str]) -> None:
        for batch in batched(ids, BATCH):
            store.soft_delete_many(self.integration_id, resource, list(batch))


def _is_partial(error: ApiError) -> bool:
    """True when only this one call may have failed, and not the token or its scopes."""

    return error.code == "service_unavailable" or is_refusal(error)


def _item(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "external_id": record["id"],
        "data": record,
        "provider_updated_at": read_moment(record.get("updatedAt")),
    }


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text)
