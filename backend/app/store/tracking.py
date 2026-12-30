"""Count record changes made during one connector job run."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class StoreTracker:
    added: int = 0
    updated: int = 0
    deleted: int = 0
    seen: set[str] = field(default_factory=set)
    # The job reads everything again: the first load or a full resync. Webhooks are not told.
    full_load: bool = False


_tracker: ContextVar[StoreTracker | None] = ContextVar("store_tracker", default=None)


def begin_tracking(*, full_load: bool = False) -> StoreTracker:
    tracker = StoreTracker(full_load=full_load)
    _tracker.set(tracker)
    return tracker


def end_tracking() -> None:
    _tracker.set(None)


def current_tracker() -> StoreTracker | None:
    return _tracker.get()


def note_seen(external_id: str) -> None:
    tracker = current_tracker()
    if tracker is not None:
        tracker.seen.add(str(external_id))


def note_added() -> None:
    tracker = current_tracker()
    if tracker is not None:
        tracker.added += 1


def note_updated() -> None:
    tracker = current_tracker()
    if tracker is not None:
        tracker.updated += 1


def note_deleted() -> None:
    tracker = current_tracker()
    if tracker is not None:
        tracker.deleted += 1
