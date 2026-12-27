"""Secret vault facade. Values are encrypted per integration."""

from __future__ import annotations

from app.kit.context import get_vault_integration
from app.vault import delete_secret, decrypt_secret, encrypt_secret


def get(name: str) -> str:
    return decrypt_secret(get_vault_integration(), name)


def set(name: str, value: str) -> None:
    encrypt_secret(get_vault_integration(), name, value)


def delete(name: str) -> None:
    delete_secret(get_vault_integration(), name)
