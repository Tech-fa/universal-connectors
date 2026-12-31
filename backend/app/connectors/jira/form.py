"""Jira connector form: the site, the account, and which projects to sync."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.kit import ui_field

from .errors import ALL_SCOPES

# Only Atlassian Cloud: the site is asked for its id, so another host must never be called.
SITE = re.compile(r"(?:https://)?([a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.atlassian\.net)(?:/.*)?")

HELP_SITE = (
    "The address of your Jira Cloud site, such as example.atlassian.net. Only addresses that end in .atlassian.net are"
    " accepted. Jira Data Center is not supported."
)
HELP_EMAIL = "The email address of the Atlassian account that made the API token."
HELP_TOKEN = (
    "Open https://id.atlassian.com/manage-profile/security/api-tokens, create an API token with scopes for Jira, and"
    f" select {ALL_SCOPES}. Atlassian shows the token only once. It works for at most 365 days."
)
HELP_PROJECTS = (
    "The keys of the projects to sync, separated by commas or line breaks, such as WEB, OPS. Leave it empty to sync"
    " every project that the account can see."
)


class JiraForm(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "x-ui": {
                "steps": [
                    {"id": "access", "title": "Access"},
                    {"id": "sync", "title": "Sync"},
                ]
            }
        }
    )

    site: str = ui_field(label="Site address", help=HELP_SITE, field_type="text", required=True, step="access")
    email: str = ui_field(label="Account email", help=HELP_EMAIL, field_type="text", required=True, step="access")
    api_token: str = ui_field(
        label="API token", help=HELP_TOKEN, field_type="secret", required=True, secret=True, step="access"
    )
    projects: str = ui_field(
        label="Projects to sync", help=HELP_PROJECTS, field_type="textarea", required=False, default="", step="sync"
    )


def site_host(settings: dict[str, Any]) -> str | None:
    """The host of the site, or None when the address is not one of Atlassian Cloud."""

    found = SITE.fullmatch(str(settings.get("site") or "").strip().lower())
    return found.group(1) if found else None


def chosen_keys(settings: dict[str, Any]) -> list[str]:
    """The project keys in the form, each once. Empty means every project."""

    words = re.split(r"[\s,;]+", str(settings.get("projects") or "").upper())
    return list(dict.fromkeys(word for word in words if word))
