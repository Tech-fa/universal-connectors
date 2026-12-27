"""Secret vault facade. Values are encrypted per integration."""

from __future__ import annotations

from typing import Any

from app.kit.context import get_vault_integration
from app.vault import VaultError, decrypt_secret, delete_secret, encrypt_secret

__all__ = ["VaultError", "delete", "get", "set"]


def get(name: str) -> Any:
    return decrypt_secret(get_vault_integration(), name)


def set(name: str, value: str) -> None:
    encrypt_secret(get_vault_integration(), name, value)


def delete(name: str) -> None:
    delete_secret(get_vault_integration(), name)
