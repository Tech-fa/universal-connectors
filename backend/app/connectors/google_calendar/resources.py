"""Google Calendar resource declarations: calendars and events."""

from __future__ import annotations

from typing import Any

from app.kit import FilterableField, ResourceType

SLUG = "google-calendar"
CALENDAR = "google-calendar.calendar"
EVENT = "google-calendar.event"


def _field(kind: str, description: str, example: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, "examples": [example]}


CALENDAR_PROPERTIES: dict[str, Any] = {
    "id": _field("string", "The Google calendar id. The main calendar has the account's address.", "ada@example.com"),
    "name": _field("string", "The name the account sees.", "Ada Lovelace"),
    "description": _field("string", "The description of the calendar.", ""),
    "timeZone": _field("string", "The IANA time zone of the calendar.", "America/Toronto"),
    "primary": _field("boolean", "True for the account's main calendar.", True),
    "accessRole": _field(
        "string",
        "What the account may do: freeBusyReader, reader, writer, owner, or another role Google adds.",
        "owner",
    ),
    "synced": _field("boolean", "True when the events of this calendar are stored here.", True),
}

ATTENDEE_PROPERTIES: dict[str, Any] = {
    "email": _field("string", "The address, in lower case.", "alan@example.com"),
    "name": _field("string", "The name, when Google knows it.", "Alan Turing"),
    "response": _field("string", "needsAction, declined, tentative or accepted.", "accepted"),
    "organizer": _field("boolean", "True for the organizer.", False),
    "optional": _field("boolean", "True when the person does not have to come.", False),
    "resource": _field("boolean", "True for a room or other resource.", False),
    "self": _field("boolean", "True for the calendar this copy of the event is in.", False),
}

EVENT_PROPERTIES: dict[str, Any] = {
    "id": _field("string", "The Google event id. It is unique inside one calendar.", "5f1a2b_20260105T140000Z"),
    "calendarId": _field("string", "The calendar this copy of the event is in.", "ada@example.com"),
    "status": _field("string", "confirmed or tentative. A cancelled event is removed.", "confirmed"),
    "title": _field("string", "The title. Empty when the account may only see that the time is taken.", "Planning"),
    "description": _field("string", "The description. It can hold HTML.", "Plan the next release."),
    "location": _field("string", "Where the event is.", "Room 1"),
    "start": _field(
        "string",
        "When it starts, ISO 8601. An all-day event starts at midnight in the calendar's time zone.",
        "2026-01-05T09:00:00-05:00",
    ),
    "end": _field(
        "string",
        "When it ends, ISO 8601. An all-day event ends at the midnight after its last day.",
        "2026-01-05T10:00:00-05:00",
    ),
    "allDay": _field("boolean", "True for an event that takes whole days.", False),
    "startDate": _field("string", "The first day of an all-day event, otherwise empty.", ""),
    "endDate": _field("string", "The day after the last day of an all-day event, otherwise empty.", ""),
    "timeZone": _field("string", "The IANA time zone the event was made in.", "America/Toronto"),
    "recurringEventId": _field(
        "string", "The id of the series, for one event of a repeating series. Otherwise empty.", "5f1a2b"
    ),
    "originalStart": _field(
        "string",
        "When this event of a series would start by the rule, even if it was moved. Otherwise empty.",
        "2026-01-05T09:00:00-05:00",
    ),
    "recurrence": {
        "type": "array",
        "items": {"type": "string"},
        "description": "The RRULE lines of a series. Only a live read of the series itself has them.",
        "examples": [[]],
    },
    "organizerEmail": _field("string", "The address of the organizer, in lower case.", "ada@example.com"),
    "attendees": {
        "type": "array",
        "items": {"type": "object", "properties": ATTENDEE_PROPERTIES},
        "description": "The invited people and rooms.",
        "examples": [
            [
                {
                    "email": "alan@example.com",
                    "name": "Alan Turing",
                    "response": "accepted",
                    "organizer": False,
                    "optional": False,
                    "resource": False,
                    "self": False,
                }
            ]
        ],
    },
    "attendeeEmails": {
        "type": "array",
        "items": {"type": "string"},
        "description": "The addresses of the attendees, in lower case.",
        "examples": [["alan@example.com"]],
    },
    "myResponse": _field(
        "string", "The answer given for this calendar. Empty when it is not an attendee.", "accepted"
    ),
    "busy": _field("boolean", "False when the event is marked as free time.", True),
    "visibility": _field("string", "default, public, private or confidential.", "default"),
    "eventType": _field(
        "string", "default, birthday, focusTime, outOfOffice, workingLocation, or another type Google adds.", "default"
    ),
    "meetingUrl": _field("string", "The video call link, or empty.", "https://meet.example.com/abc"),
    "url": _field("string", "The event in Google Calendar.", "https://calendar.example.com/event?eid=1"),
    "createdAt": _field("string", "When the event was made, ISO 8601.", "2026-01-02T03:04:05.000Z"),
    "updatedAt": _field("string", "When the event last changed at Google, ISO 8601.", "2026-01-02T03:04:05.000Z"),
}

# Events come first: "Sync now" in the web app syncs the first resource.
RESOURCE_TYPES = [
    ResourceType(
        name=EVENT,
        schema={
            "type": "object",
            "required": ["id", "calendarId", "status", "start", "end"],
            "properties": EVENT_PROPERTIES,
        },
        filterable_fields=(
            FilterableField(path="calendarId", type="string"),
            FilterableField(path="start", type="datetime"),
            FilterableField(path="end", type="datetime"),
            FilterableField(path="status", type="string"),
            FilterableField(path="attendeeEmails", type="string list"),
            FilterableField(path="organizerEmail", type="string"),
            FilterableField(path="recurringEventId", type="string"),
            FilterableField(path="allDay", type="boolean"),
        ),
        searchable_fields=("title", "description", "location"),
    ),
    ResourceType(
        name=CALENDAR,
        schema={"type": "object", "required": ["id", "name"], "properties": CALENDAR_PROPERTIES},
        filterable_fields=(
            FilterableField(path="name", type="string"),
            FilterableField(path="primary", type="boolean"),
            FilterableField(path="synced", type="boolean"),
        ),
        searchable_fields=("name",),
    ),
]
