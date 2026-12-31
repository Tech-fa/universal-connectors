"""GitHub connector: form, sync, and read-only endpoints for issues, pull requests, comments and releases."""

from __future__ import annotations

from fastapi import APIRouter

from app.kit import ConnectorJob

from .connection_test import test_connection
from .form import GitHubForm
from .resources import REPOSITORY, RESOURCE_TYPES, SLUG
from .routes import router as read_router
from .sync import run_backfill, run_sync
from .workflows import workflows as workflows

API_BASE = "https://api.github.com"

router = APIRouter()
router.include_router(read_router)


def point_at(base_url: str) -> None:
    """Aim this connector at a running fake GitHub server."""

    global API_BASE
    API_BASE = base_url


slug = SLUG
name = "GitHub"
description = "Read issues, pull requests, comments and releases."
icon = "github"
form = GitHubForm
resource_types = RESOURCE_TYPES
# Both jobs read every resource. They belong to the repositories, because the core deletes the records of a job's
# own resource that a full run did not write, and only the repositories are written whole in each run.
jobs = [
    ConnectorJob(
        type="github.backfill",
        handler=run_backfill,
        kind="backfill",
        resource=REPOSITORY,
        trigger="connect",
    ),
    ConnectorJob(
        type="github.sync",
        handler=run_sync,
        kind="incremental",
        resource=REPOSITORY,
        schedule="15m",
        trigger="sync",
    ),
]
connection_test = test_connection
oauth = None
