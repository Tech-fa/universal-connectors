"""Jira connection test: the site exists, the token works with every scope, and the projects can be seen."""

from __future__ import annotations

from typing import Any

from app.kit.errors import ApiError

from .client import JiraClient
from .form import chosen_keys, site_host

TOKEN_ERRORS = frozenset({"integration_disconnected", "provider_scope_missing"})


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    if site_host(config) is None:
        return _problem(
            "site",
            "The site address must end in .atlassian.net.",
            "Copy the address from the browser while Jira is open, such as example.atlassian.net.",
        )
    client = JiraClient(config)
    keys = chosen_keys(config)
    try:
        me = client.myself()
        missing = []
        if keys:
            missing = [key for key in keys if client.project(key) is None]
        elif not client.sees_a_project():
            return _problem("api_token", "This account sees no project.", "Use an account that can browse a project.")
        client.can_read_sprints()
    except ApiError as exc:
        # The only call that is refused as invalid here is the one that looks up the site.
        field = "api_token" if exc.code in TOKEN_ERRORS else "site" if exc.code == "invalid_request" else ""
        return _problem(field, exc.message, exc.hint or "Try again.")
    if missing:
        return _problem(
            "projects",
            f"This account sees no project with the key {', '.join(missing)}.",
            "Check the keys in Jira. The key is the part of an issue before the number, such as WEB in WEB-12.",
        )
    return {"ok": True, "email": str(me.get("emailAddress") or "")}


def _problem(field: str, message: str, hint: str) -> dict[str, Any]:
    return {"ok": False, "problems": [{"field": field, "message": message, "hint": hint}]}
