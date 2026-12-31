"""Jira workflows for the agent guide."""

from __future__ import annotations

from app.kit import Workflow, WorkflowStep

_PREFIX = "jira_integration__integration_id_"

FIND_INTEGRATION = WorkflowStep(
    operation_id="list_integrations_api_integrations_get",
    instruction="Keep the id of an active integration. Send connector=jira and status=active.",
)
LIST_ISSUES = f"list_issues_{_PREFIX}_issues_get"
LIST_COMMENTS = f"list_comments_{_PREFIX}_comments_get"

workflows = [
    Workflow(
        name="Report on the current sprint",
        description="See what is planned, in progress and done in the sprint that runs now.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=f"list_sprints_{_PREFIX}_sprints_get",
                instruction="Send state=active and keep the id. goal says what the sprint is for.",
            ),
            WorkflowStep(
                operation_id=LIST_ISSUES,
                instruction=(
                    "Send sprint with that id, and read every page. Group the issues by statusCategory: todo,"
                    " in_progress and done."
                ),
            ),
        ),
    ),
    Workflow(
        name="Find out why an issue is blocked",
        description="Read an issue, what blocks it, and what people wrote about it.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=f"read_issue_{_PREFIX}_issues__issue__get",
                instruction="Send the key as issue. links names the issues that block it, with their status.",
            ),
            WorkflowStep(
                operation_id=LIST_COMMENTS,
                instruction="Send issue with the key and sort=-created for the latest comments first.",
            ),
        ),
    ),
    Workflow(
        name="Catch up on a project",
        description="List what changed in a project since a moment.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=LIST_ISSUES,
                instruction="Send project with the key, and updated_after with the last time you looked.",
            ),
        ),
    ),
]
