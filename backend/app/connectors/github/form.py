"""GitHub connector form: the token, and which repositories to sync."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.kit import ui_field

from .errors import PERMISSIONS

# A name of a repository, or its address as copied from the browser.
REPOSITORY = re.compile(
    r"(?:https://github\.com/)?([A-Za-z0-9](?:[A-Za-z0-9_-]{0,38}))/((?!\.{1,2}(?:/|$))[A-Za-z0-9._-]{1,100})(?:/.*)?"
)

HELP_TOKEN = (
    "Open https://github.com/settings/personal-access-tokens/new, select the owner of the repositories and the"
    f" repositories, and give read-only access to {PERMISSIONS}. Do not give write access: nothing here needs it."
    " GitHub shows the token only once."
)
HELP_REPOSITORIES = (
    "The repositories to sync, separated by commas or line breaks, such as octo-org/website. The token must have"
    " access to each of them. Public repositories always work."
)


class GitHubForm(BaseModel):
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

    token: str = ui_field(
        label="Fine-grained personal access token",
        help=HELP_TOKEN,
        field_type="secret",
        required=True,
        secret=True,
        step="access",
    )
    repositories: str = ui_field(
        label="Repositories to sync", help=HELP_REPOSITORIES, field_type="textarea", required=True, step="sync"
    )


def chosen_repositories(settings: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The names in the form as owner/name in lower case, each once, and the entries that are not such a name."""

    names: list[str] = []
    wrong: list[str] = []
    for word in re.split(r"[\s,;]+", str(settings.get("repositories") or "")):
        found = REPOSITORY.fullmatch(word)
        if found:
            names.append(f"{found[1]}/{found[2].removesuffix('.git')}".lower())
        elif word:
            wrong.append(word)
    return list(dict.fromkeys(names)), wrong
