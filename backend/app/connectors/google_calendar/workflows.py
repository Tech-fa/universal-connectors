"""Google Calendar workflows for the agent guide."""

from __future__ import annotations

from app.kit import Workflow, WorkflowStep

_PREFIX = "google_calendar_integration__integration_id_"

FIND_INTEGRATION = WorkflowStep(
    operation_id="list_integrations_api_integrations_get",
    instruction="Keep the id of an active integration. Send connector=google-calendar and status=active.",
)
READ_ACCOUNT = WorkflowStep(
    operation_id=f"read_account_{_PREFIX}_account_get",
    instruction="Keep timeZone. A date you send without a time is read in that zone.",
)

workflows = [
    Workflow(
        name="Find a free time",
        description="Find when the account and other people are all free. Nothing is booked.",
        steps=(
            FIND_INTEGRATION,
            READ_ACCOUNT,
            WorkflowStep(
                operation_id=f"read_free_busy_{_PREFIX}_free_busy_get",
                instruction=(
                    "Send start and end for one working day, with the offset of that time zone. Put primary and the"
                    " addresses of the other people in calendars, and the length of the meeting in min_minutes."
                    " Choose from free. If it is empty, try the next day."
                ),
            ),
        ),
    ),
    Workflow(
        name="See what is planned",
        description="List the events of a day or a week, from every synced calendar.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=f"list_events_{_PREFIX}_events_get",
                instruction=(
                    "Send after and before as dates; before includes that day. Follow next_cursor to the end. An event"
                    " with busy=false or myResponse=declined does not take up time."
                ),
            ),
        ),
    ),
    Workflow(
        name="Find the meetings with a person",
        description="List the events a person is invited to, then read the newest copy of one.",
        steps=(
            FIND_INTEGRATION,
            WorkflowStep(
                operation_id=f"list_events_{_PREFIX}_events_get",
                instruction="Send attendee with the person's address. Keep calendarId and id of one event.",
            ),
            WorkflowStep(
                operation_id=f"read_event_{_PREFIX}_calendars__calendar_id__events__event_id__get",
                instruction="Percent-encode the calendar id. Send live=true for the current details from Google.",
            ),
        ),
    ),
]
