"""Gmail workflows for the agent guide."""

from __future__ import annotations

from app.kit import Workflow, WorkflowStep

FIND_INTEGRATION = WorkflowStep(
    operation_id="list_integrations_api_integrations_get",
    instruction="Keep the id of an active Gmail integration. Send connector=gmail and status=active.",
)

workflows = [
    Workflow(
        name="Find unread mail",
        description="Find an active Gmail integration, then list the unread messages stored for it.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id="list_messages_gmail_integration__integration_id__messages_get",
                instruction="Call with unread=true. Keep the message ids. Stored mail may wait for the next sync.",
            ),
        ),
    ),
    Workflow(
        name="Read a thread",
        description="Find a stored message, then open the conversation it belongs to.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id="list_messages_gmail_integration__integration_id__messages_get",
                instruction="Keep the threadId of one message.",
            ),
            WorkflowStep(
                operation_id="read_thread_gmail_integration__integration_id__threads__thread_id__get",
                instruction="Read that thread. The stored messages come back oldest first.",
            ),
        ),
    ),
    Workflow(
        name="Reply",
        description="This sends a real email. Find a message, then reply in its thread. Send an Idempotency-Key.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id="list_messages_gmail_integration__integration_id__messages_get",
                instruction="Keep the id of the message to answer.",
            ),
            WorkflowStep(
                operation_id="reply_message_gmail_integration__integration_id__messages__message_id__reply_post",
                instruction="This sends a real email. Send an Idempotency-Key so a retry does not send twice.",
            ),
        ),
    ),
    Workflow(
        name="Send with an attachment",
        description="This sends a real email. Send one message with a file. Send an Idempotency-Key.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id="send_message_gmail_integration__integration_id__messages_send_post",
                instruction=(
                    "This sends a real email. Put the file in attachments as standard base64."
                    " Send an Idempotency-Key so a retry does not send twice."
                ),
            ),
        ),
    ),
    Workflow(
        name="Label and archive",
        description="Create a label, put it on a message, then archive the message.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id="list_messages_gmail_integration__integration_id__messages_get",
                instruction="Keep the id of the message to label.",
            ),
            WorkflowStep(
                operation_id="create_label_gmail_integration__integration_id__labels_post",
                instruction="Create the label. Send an Idempotency-Key. Keep the label id.",
            ),
            WorkflowStep(
                operation_id="modify_message_gmail_integration__integration_id__messages__message_id__modify_post",
                instruction="Add the new label id. Send an Idempotency-Key.",
            ),
            WorkflowStep(
                operation_id="archive_message_gmail_integration__integration_id__messages__message_id__archive_post",
                instruction="Archive the message. Send an Idempotency-Key.",
            ),
        ),
    ),
]
