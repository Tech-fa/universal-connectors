"""Google Calendar connector form: OAuth credentials and what to sync."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from app.kit import ui_field

CONSOLE = "Google Cloud Console"
DEFAULT_PAST_DAYS = 30
DEFAULT_FUTURE_DAYS = 365
MAX_DAYS = 1825

HELP_NAME = (
    f"A name for this integration. In {CONSOLE} you do not need a matching name; "
    "this label is only shown in Universal Connectors."
)
HELP_CLIENT_ID = (
    f"OAuth client ID from {CONSOLE}. Open APIs & Services → Credentials, create an OAuth "
    "client of type Web application, and paste the client ID here. Add the redirect URL "
    "shown beside this field to Authorized redirect URIs."
)
HELP_CLIENT_SECRET = (
    f"OAuth client secret from {CONSOLE}. On the same Web application client, copy the "
    "client secret. Keep it private. The redirect URL beside this field must be listed "
    "under Authorized redirect URIs."
)
HELP_ACCESS = (
    "Read only is enough for everything this connector does today. Read and write also asks "
    "Google for permission to change events, but no endpoint changes events yet. Enable the "
    f"Google Calendar API in {CONSOLE} under APIs & Services → Library, and add the matching "
    "scopes on the OAuth consent screen."
)
HELP_CALENDARS = (
    "The calendars to sync, one on each line. Use the calendar ID, the exact name, or primary for the "
    "main calendar. Leave empty to sync every calendar in the account's list. Google Calendar "
    f"shows the ID under Settings → Integrate calendar. {CONSOLE} is not used for this field."
)
HELP_PAST_DAYS = (
    f"How many days back to load events on the first sync. The default is {DEFAULT_PAST_DAYS}. "
    f"{CONSOLE} is not used for this field."
)
HELP_FUTURE_DAYS = (
    f"How many days ahead to keep events for. The default is {DEFAULT_FUTURE_DAYS}. Repeating "
    f"events are stored up to this day, and the day moves forward by itself. {CONSOLE} is not "
    "used for this field."
)


class GoogleCalendarForm(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "x-ui": {
                "steps": [
                    {"id": "oauth", "title": "Google sign-in"},
                    {"id": "sync", "title": "Sync"},
                ]
            }
        }
    )

    name: str = ui_field(
        label="Name",
        help=HELP_NAME,
        field_type="text",
        required=False,
        default="",
        step="oauth",
        max_length=255,
    )
    client_id: str = ui_field(
        label="Google OAuth client ID",
        help=HELP_CLIENT_ID,
        field_type="text",
        required=True,
        step="oauth",
    )
    client_secret: str = ui_field(
        label="Google OAuth client secret",
        help=HELP_CLIENT_SECRET,
        field_type="secret",
        required=True,
        secret=True,
        step="oauth",
    )
    access: str = ui_field(
        label="Access",
        help=HELP_ACCESS,
        field_type="select",
        required=False,
        default="read_only",
        options=["read_only", "read_write"],
        step="oauth",
    )
    # Not a multi-select: the form is filled in before sign-in, so there are no calendars to offer yet.
    calendars: str = ui_field(
        label="Calendars to sync",
        help=HELP_CALENDARS,
        field_type="textarea",
        required=False,
        default="",
        step="sync",
    )
    past_days: int = ui_field(
        label="Days back",
        help=HELP_PAST_DAYS,
        field_type="number",
        required=False,
        default=DEFAULT_PAST_DAYS,
        minimum=0,
        maximum=MAX_DAYS,
        step="sync",
    )
    future_days: int = ui_field(
        label="Days ahead",
        help=HELP_FUTURE_DAYS,
        field_type="number",
        required=False,
        default=DEFAULT_FUTURE_DAYS,
        minimum=1,
        maximum=MAX_DAYS,
        step="sync",
    )


def chosen_calendars(settings: dict[str, Any]) -> list[str]:
    """The calendars named on the form, or an empty list for every calendar."""

    lines = str(settings.get("calendars") or "").splitlines()
    return list(dict.fromkeys(line.strip() for line in lines if line.strip()))


def window_days(settings: dict[str, Any]) -> tuple[int, int]:
    """How many days back and ahead to load."""

    past = settings.get("past_days")
    future = settings.get("future_days")
    return (
        DEFAULT_PAST_DAYS if past is None else int(past),
        DEFAULT_FUTURE_DAYS if future is None else int(future),
    )
