"""GitHub connection test: the token works, it can read a repository from the form, and it has each permission."""

from __future__ import annotations

from typing import Any

from app.kit.errors import ApiError

from .client import GitHubClient
from .form import chosen_repositories
from .sync import ISSUES, PULL_REQUESTS, RELEASES, turned_off

ONE: dict[str, str] = {"per_page": "1"}
NAME_HINT = "Write each one as owner/name, such as octo-org/website."


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    names, wrong = chosen_repositories(config)
    if wrong or not names:
        message = f"This is not the name of a repository: {', '.join(wrong)}." if wrong else "Name a repository."
        return _problem("repositories", message, NAME_HINT)
    client = GitHubClient(config)
    try:
        login = str(client.user().get("login") or "")
        readable: list[dict[str, Any]] = []
        for name in names:
            try:
                readable.append(client.repository(name))
            except ApiError as exc:
                if exc.code not in {"not_found", "provider_scope_missing"}:
                    raise
        if not readable:
            return _problem(
                "repositories",
                f"This token can read none of the repositories: {', '.join(names)}.",
                "Check the names. On the token, select the owner and the repositories. An organization may have to"
                " approve the token first.",
            )
        # A token has the same permissions in all its repositories. A public one can be read without them.
        _check_permissions(client, next((raw for raw in readable if raw.get("private")), readable[0]))
    except ApiError as exc:
        field = "token" if exc.code in {"integration_disconnected", "provider_scope_missing"} else ""
        return _problem(field, exc.message, exc.hint or "Try again.")
    return {"ok": True, "email": login}


def _check_permissions(client: GitHubClient, raw: dict[str, Any]) -> None:
    off = turned_off(raw)
    for listing in (ISSUES, PULL_REQUESTS, RELEASES):
        if listing.name not in off:
            what = f"{listing.name} of {raw['full_name']}"
            client.page(f"/repos/{raw['full_name']}{listing.path}", ONE, what=what)


def _problem(field: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "problems": [{"field": field, "message": message, "hint": hint}]}
