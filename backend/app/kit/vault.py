"""Secret vault facade. Encryption lands in a later ticket."""

from __future__ import annotations


def get(name: str) -> str:
    raise NotImplementedError("kit.vault.get is filled by a later ticket")


def set(name: str, value: str) -> None:
    raise NotImplementedError("kit.vault.set is filled by a later ticket")


def delete(name: str) -> None:
    raise NotImplementedError("kit.vault.delete is filled by a later ticket")
