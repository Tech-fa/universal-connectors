"""GitHub workflows for the agent guide."""

from __future__ import annotations

from app.kit import Workflow, WorkflowStep

_PREFIX = "github_integration__integration_id_"

FIND_INTEGRATION = WorkflowStep(
    operation_id="list_integrations_api_integrations_get",
    instruction="Keep the id of an active integration. Send connector=github and status=active.",
)
LIST_ISSUES = f"list_issues_{_PREFIX}_issues_get"
LIST_PULL_REQUESTS = f"list_pull_requests_{_PREFIX}_pull_requests_get"
LIST_RELEASES = f"list_releases_{_PREFIX}_releases_get"

workflows = [
    Workflow(
        name="Find the issue that a customer writes about",
        description="Match a message to an issue, and see what was said and done about it.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=LIST_ISSUES,
                instruction=(
                    "Send q with one or two words from the message. Every word must be in the issue, so use fewer"
                    " words when nothing is found. Keep repository and number."
                ),
            ),
            WorkflowStep(
                operation_id=f"read_thread_{_PREFIX}_threads__owner___name___number__get",
                instruction="Send the owner, the name and the number to read the issue with its comments.",
            ),
        ),
    ),
    Workflow(
        name="See whether a fix is released",
        description="Find the pull request with a fix, and the releases that came after it was merged.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=LIST_PULL_REQUESTS,
                instruction="Send q with words from the fix and state=merged. Keep repository and mergedAt.",
            ),
            WorkflowStep(
                operation_id=LIST_RELEASES,
                instruction=(
                    "Send that repository. A release with a publishedAt after mergedAt may have the fix. Read its body"
                    " before you say so, because a release can come from an older branch."
                ),
            ),
        ),
    ),
    Workflow(
        name="Catch up on a repository",
        description="List the issues and pull requests that changed since a moment.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=LIST_ISSUES,
                instruction="Send repository, and updated_after with the last time you looked.",
            ),
            WorkflowStep(
                operation_id=LIST_PULL_REQUESTS,
                instruction="Send the same repository and updated_after.",
            ),
        ),
    ),
]
