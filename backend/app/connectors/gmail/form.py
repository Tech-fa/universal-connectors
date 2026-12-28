"""Gmail connector form: OAuth credentials and optional sync settings."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.kit import ui_field

CONSOLE = "Google Cloud Console"

HELP_NAME = (
    f"A name for this Gmail integration. In {CONSOLE} you do not need a matching name; "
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
    f"Read only asks Google for gmail.readonly. Read and write asks for gmail.modify and "
    f"gmail.send. Enable the Gmail API in {CONSOLE} under APIs & Services → Library, and "
    "add the matching scopes on the OAuth consent screen."
)
HELP_LABELS = (
    "Labels to sync. Leave empty to sync every label except SPAM and TRASH. "
    f"Create labels in Gmail if you need them. {CONSOLE} is not used for this field."
)
HELP_BACKFILL = (
    "How far back to load mail on the first sync: since a date, the last N messages, "
    f"or the last 30 days (the default). {CONSOLE} is not used for this field."
)
HELP_BACKFILL_SINCE = (
    "When backfill is since a date, the first day to load. "
    f"{CONSOLE} is not used for this field."
)
HELP_BACKFILL_COUNT = (
    "When backfill is the last N messages, how many messages to load. "
    f"{CONSOLE} is not used for this field."
)
HELP_BACKFILL_DAYS = (
    "When backfill is the last days, how many days to load. The default is 30. "
    f"{CONSOLE} is not used for this field."
)
HELP_POLL = (
    "How often to check Gmail for new mail, in minutes. The default is 1. "
    f"{CONSOLE} is not used for this field."
)
HELP_PUBSUB_PROJECT = (
    f"Optional. Google Cloud project ID from {CONSOLE} if you will use Pub/Sub push later. "
    "Only the OAuth fields are needed to start."
)
HELP_PUBSUB_TOPIC = (
    f"Optional. Pub/Sub topic as projects/<project>/topics/<topic>. Create it in {CONSOLE} "
    "under Pub/Sub → Topics."
)
HELP_PUBSUB_SUBSCRIPTION = (
    f"Optional. Pull subscription name from {CONSOLE} under Pub/Sub → Subscriptions."
)
HELP_PUBSUB_ACCOUNT = (
    f"Optional. Service-account JSON key file from {CONSOLE} under IAM → Service accounts. "
    "Stored as a secret."
)


class GmailForm(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "x-ui": {
                "steps": [
                    {"id": "oauth", "title": "Google sign-in"},
                    {"id": "sync", "title": "Sync"},
                    {"id": "pubsub", "title": "Pub/Sub (optional)"},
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
    labels: list[str] = ui_field(
        label="Labels to sync",
        help=HELP_LABELS,
        field_type="multi-select",
        required=False,
        default=[],
        step="sync",
    )
    backfill: str = ui_field(
        label="Backfill",
        help=HELP_BACKFILL,
        field_type="select",
        required=False,
        default="last_days",
        options=["since_date", "last_messages", "last_days"],
        step="sync",
    )
    backfill_since: str = ui_field(
        label="Backfill since",
        help=HELP_BACKFILL_SINCE,
        field_type="date",
        required=False,
        default=None,
        step="sync",
    )
    backfill_count: int = ui_field(
        label="Backfill message count",
        help=HELP_BACKFILL_COUNT,
        field_type="number",
        required=False,
        default=None,
        minimum=1,
        step="sync",
    )
    backfill_days: int = ui_field(
        label="Backfill days",
        help=HELP_BACKFILL_DAYS,
        field_type="number",
        required=False,
        default=30,
        minimum=1,
        step="sync",
    )
    poll_interval_minutes: int = ui_field(
        label="Polling interval (minutes)",
        help=HELP_POLL,
        field_type="number",
        required=False,
        default=1,
        minimum=1,
        step="sync",
    )
    pubsub_project_id: str = ui_field(
        label="Google Cloud project ID",
        help=HELP_PUBSUB_PROJECT,
        field_type="text",
        required=False,
        default="",
        step="pubsub",
    )
    pubsub_topic: str = ui_field(
        label="Pub/Sub topic",
        help=HELP_PUBSUB_TOPIC,
        field_type="text",
        required=False,
        default="",
        pattern=r"^$|^projects/[^/]+/topics/[^/]+$",
        step="pubsub",
    )
    pubsub_subscription: str = ui_field(
        label="Pub/Sub pull subscription",
        help=HELP_PUBSUB_SUBSCRIPTION,
        field_type="text",
        required=False,
        default="",
        step="pubsub",
    )
    pubsub_service_account: str = ui_field(
        label="Pub/Sub service-account JSON",
        help=HELP_PUBSUB_ACCOUNT,
        field_type="json-file",
        required=False,
        default=None,
        secret=True,
        step="pubsub",
    )
