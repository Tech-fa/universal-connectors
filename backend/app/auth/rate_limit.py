from __future__ import annotations

import time
from collections import defaultdict

WINDOW_SECONDS = 15 * 60
MAX_FAILURES = 5

_failures: dict[tuple[str, str], list[float]] = defaultdict(list)


def reset_rate_limit() -> None:
    _failures.clear()


def _prune(key: tuple[str, str], now: float) -> list[float]:
    kept = [stamp for stamp in _failures[key] if now - stamp < WINDOW_SECONDS]
    if kept:
        _failures[key] = kept
    else:
        _failures.pop(key, None)
    return kept


def is_rate_limited(email: str, client_ip: str) -> bool:
    now = time.time()
    return len(_prune((email, client_ip), now)) >= MAX_FAILURES


def record_failure(email: str, client_ip: str) -> None:
    now = time.time()
    key = (email, client_ip)
    stamps = _prune(key, now)
    stamps.append(now)
    _failures[key] = stamps


def clear_failures(email: str, client_ip: str) -> None:
    _failures.pop((email, client_ip), None)
