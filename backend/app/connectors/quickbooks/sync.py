"""Copy the company's records into the record store, and keep them up to date.

Each kind of record has its own position: the time up to which it is known. One call asks for
everything that changed since then. A kind is read in full when it is new, when it was not synced
for so long that QuickBooks no longer knows what changed, and when more changed than fits in one
answer.

QuickBooks does not say whether a customer counts as changed when only their balance moves, as it does
with every invoice. So the lists that carry a balance or stock are also read in full once a day.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import batched
from typing import Any

from app.kit import jobs as kit_jobs
from app.kit import runtime
from app.kit.errors import RateLimitError

from .client import PAGE, QuickBooksClient, is_deleted
from .company import connected_company, require_connected_company
from .entities import ENTITIES, Entity
from .errors import unavailable_error
from .parse import provider_updated_at, read_moment
from .stored import stored_ids

# QuickBooks knows the changes of the last 30 days. A day is kept back for clocks and slow runs.
CHANGES_KEPT = timedelta(days=29)
# Asked for again each time, so a change that was being saved during the last sync is not missed.
OVERLAP = timedelta(minutes=5)
# How long a balance may go unread when QuickBooks reports no change.
BALANCES_KEPT = timedelta(days=1)
FULL_READS = 3
NOT_CONNECTED = "No QuickBooks company is connected yet. Check the company ID on the form."
NOT_CONNECTED_WAIT = timedelta(minutes=5)
IDS_IN_ONE_CALL = 100
DELETE_BATCH = 5000  # Postgres takes at most 65,535 values in one statement


def run_backfill(payload: dict[str, Any]) -> dict[str, Any]:
    """Read every record again."""

    del payload
    return _Sync().run(full=True)


def run_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """Fetch what changed since the last sync."""

    del payload
    return _Sync().run(full=False)


class _Sync:
    """One run for one integration."""

    def __init__(self) -> None:
        context = kit_jobs.job_context()
        settings = dict(context.settings)
        if not connected_company():
            # The first load is queued even when the connection test failed. A failure would use up its
            # tries, and the integration would then stay in error after the company ID is corrected.
            raise RateLimitError(NOT_CONNECTED, retry_at=runtime.now() + NOT_CONNECTED_WAIT)
        require_connected_company(settings)
        self.integration_id = context.integration_id
        self.client = QuickBooksClient(settings)

    def run(self, *, full: bool) -> dict[str, Any]:
        known = {} if full else self._known()
        unknown = [entity for entity in ENTITIES if entity not in known]
        if known:
            unknown += self._read_changes(known)
        for entity in known:
            if entity.is_list and entity not in unknown and self._balances_are_old(entity):
                self._read_all(entity)
        if unknown:
            kit_jobs.begin_full_load()
        for entity in unknown:
            self._read_all(entity)
        return {"ok": True}

    def _known(self) -> dict[Entity, datetime]:
        """The time up to which each kind is known, for those whose changes can still be asked for."""

        oldest = runtime.now() - CHANGES_KEPT
        positions = {entity: _moment(entity, "since") for entity in ENTITIES}
        return {entity: since for entity, since in positions.items() if since is not None and since > oldest}

    def _balances_are_old(self, entity: Entity) -> bool:
        read = _moment(entity, "fullReadAt")
        return read is None or runtime.now() - read >= BALANCES_KEPT

    def _read_changes(self, known: dict[Entity, datetime]) -> list[Entity]:
        """Save what changed. Return the kinds with more changes than fit in one answer."""

        changes = self.client.changes(known, since=min(known.values()))
        if not changes.complete:
            # QuickBooks does not say what it left out, so ask for each kind on its own.
            if len(known) == 1:
                return list(known)
            return [entity for each in known.items() for entity in self._read_changes(dict([each]))]
        for entity in known:
            records = changes.records[entity.name]
            self._save(
                entity,
                [raw for raw in records if not is_deleted(raw)],
                deletes=[str(raw["Id"]) for raw in records if is_deleted(raw)],
                position={**_position(entity), "since": _since(changes.read_at)},
            )
        return []

    def _read_all(self, entity: Entity) -> None:
        """Read every record, then remove the stored ones that no longer exist."""

        for _try in range(FULL_READS):
            found = self._read_pages(entity)
            if found is not None:
                break
        else:
            raise unavailable_error()
        read_at, seen = found
        missing = stored_ids(self.integration_id, entity.resource) - seen
        still_there: list[dict[str, Any]] = []
        for ids in batched(sorted(missing), IDS_IN_ONE_CALL):
            # Asked for by id before they are removed: a wrong deletion is worse than one more call.
            still_there += self.client.find(entity, ids).records
        missing -= {str(raw["Id"]) for raw in still_there}
        self._save(
            entity,
            still_there,
            deletes=missing,
            position={"since": _since(read_at), "fullReadAt": read_at.isoformat()},
        )

    def _read_pages(self, entity: Entity) -> tuple[datetime, set[str]] | None:
        """Save every page. Return when the reading started and the ids, or None when the list moved.

        QuickBooks pages by position. When a record is deleted, the ones after it move up, and the
        next page would skip one. So each page starts with the last record of the page before it.
        """

        page = self.client.list_page(entity, start=1)
        read_at = page.read_at
        seen: set[str] = set()
        start = 1
        while True:
            self._save(entity, page.records)
            ids = [str(raw["Id"]) for raw in page.records]
            seen.update(ids)
            if len(ids) < PAGE:
                return read_at, seen
            start += PAGE - 1
            page = self.client.list_page(entity, start=start)
            if not page.records or str(page.records[0]["Id"]) != ids[-1]:
                return None

    def _save(
        self,
        entity: Entity,
        records: list[dict[str, Any]],
        *,
        deletes: Iterable[str] = (),
        position: dict[str, str] | None = None,
    ) -> None:
        """Save records. A new position is saved with the last of them, in the same transaction."""

        upserts = {
            str(raw["Id"]): {
                "external_id": str(raw["Id"]),
                "data": entity.parse(raw),
                "provider_updated_at": provider_updated_at(raw),
            }
            for raw in records
        }
        saved = _position(entity) or None
        batches = [list(batch) for batch in batched(sorted(deletes), DELETE_BATCH)] or [[]]
        for batch in batches[:-1]:
            kit_jobs.commit_progress(saved, resource=entity.resource, deletes=batch)
        kit_jobs.commit_progress(
            position or saved, resource=entity.resource, upserts=list(upserts.values()), deletes=batches[-1]
        )


def _position(entity: Entity) -> dict[str, str]:
    saved = kit_jobs.get_position(entity.resource)
    return dict(saved) if isinstance(saved, dict) else {}


def _moment(entity: Entity, key: str) -> datetime | None:
    return read_moment(_position(entity).get(key))


def _since(read_at: datetime) -> str:
    return (read_at - OVERLAP).isoformat()
