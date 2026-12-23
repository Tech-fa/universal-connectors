from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

JobHandler = Callable[[dict[str, Any]], dict[str, Any] | None]

_HANDLERS: dict[str, JobHandler] = {}


def register_handler(job_type: str, handler: JobHandler) -> None:
    _HANDLERS[job_type] = handler


def get_handler(job_type: str) -> JobHandler | None:
    return _HANDLERS.get(job_type)


def run_test_job(payload: dict[str, Any]) -> dict[str, Any]:
    sleep_for = float(payload.get("sleep") or 0)
    if sleep_for > 0:
        time.sleep(sleep_for)
    result = dict(payload)
    result["ran"] = True
    return result


register_handler("test", run_test_job)
