"""Record store facade. Query APIs land in a later ticket."""

from __future__ import annotations

from typing import Any


def get(connector: str, resource: str, record_id: str) -> dict[str, Any]:
    raise NotImplementedError("kit.store.get is filled by a later ticket")


def put(connector: str, resource: str, record_id: str, data: dict[str, Any]) -> dict[str, Any]:
    raise NotImplementedError("kit.store.put is filled by a later ticket")


def list_records(connector: str, resource: str) -> list[dict[str, Any]]:
    raise NotImplementedError("kit.store.list_records is filled by a later ticket")
