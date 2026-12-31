"""Jira Cloud connector: form, sync, and read-only endpoints for projects, issues, comments and sprints."""

from __future__ import annotations

from fastapi import APIRouter

from app.kit import ConnectorJob

from .connection_test import test_connection
from .form import JiraForm
from .resources import PROJECT, RESOURCE_TYPES, SLUG
from .routes import router as read_router
from .sync import run_backfill, run_sync
from .workflows import workflows as workflows

API_BASE = "https://api.atlassian.com"
SITE_BASE = "https://{site}"

router = APIRouter()
router.include_router(read_router)


def point_at(base_url: str) -> None:
    """Aim this connector at a running fake Jira server."""

    global API_BASE, SITE_BASE
    API_BASE = base_url
    SITE_BASE = f"{base_url}/site/{{site}}"


slug = SLUG
name = "Jira"
description = "Read what is planned, blocked and done, with the comments."
icon = "jira"
form = JiraForm
resource_types = RESOURCE_TYPES
# Both jobs read every resource. They belong to the projects, because the core deletes the records of a job's
# own resource that a full run did not write, and only the projects are written whole in each run.
jobs = [
    ConnectorJob(
        type="jira.backfill",
        handler=run_backfill,
        kind="backfill",
        resource=PROJECT,
        trigger="connect",
    ),
    ConnectorJob(
        type="jira.sync",
        handler=run_sync,
        kind="incremental",
        resource=PROJECT,
        schedule="15m",
        trigger="sync",
    ),
]
connection_test = test_connection
oauth = None
