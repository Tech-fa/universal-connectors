"""QuickBooks workflows for the agent guide."""

from __future__ import annotations

from app.kit import Workflow, WorkflowStep

_PREFIX = "quickbooks_integration__integration_id_"

FIND_INTEGRATION = WorkflowStep(
    operation_id="list_integrations_api_integrations_get",
    instruction="Keep the id of an active integration. Send connector=quickbooks and status=active.",
)
LIST_INVOICES = f"list_invoices_{_PREFIX}_invoices_get"

workflows = [
    Workflow(
        name="List overdue invoices",
        description="See who is late, by how much, and how to reach them. Nothing is sent to anyone.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=LIST_INVOICES,
                instruction=(
                    "Send status=overdue and sort=dueDate. Follow next_cursor to the end. balance is what is still"
                    " owed. Add up amounts only when currency is the same. Keep customerId."
                ),
            ),
            WorkflowStep(
                operation_id=f"read_customer_{_PREFIX}_customers__record_id__get",
                instruction="Send customerId as record_id to get the email address and phone number.",
            ),
        ),
    ),
    Workflow(
        name="See what one customer owes",
        description="Find a customer, list their unpaid invoices, and check the payments not matched to an invoice.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=f"list_customers_{_PREFIX}_customers_get",
                instruction="Send part of the name as whole words in q. Keep id.",
            ),
            WorkflowStep(operation_id=LIST_INVOICES, instruction="Send customer with that id, and status=open."),
            WorkflowStep(
                operation_id=f"list_payments_{_PREFIX}_payments_get",
                instruction="Send customer with that id, and unapplied=true. This money may cover an open invoice.",
            ),
        ),
    ),
    Workflow(
        name="Plan the bills to pay",
        description="List what the company owes vendors and when it is due. Nothing is paid.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=f"list_bills_{_PREFIX}_bills_get",
                instruction="Send status=open, sort=dueDate, and due_to with the last day to plan for.",
            ),
        ),
    ),
]
