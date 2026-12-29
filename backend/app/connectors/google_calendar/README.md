# Google Calendar connector

Connect one Google account to this install and read its calendars, events, and free time. Only the Google OAuth client ID and client secret are needed to start. One integration holds one account. Reconnecting a different account is refused.

This connector only reads. It cannot create, change or delete an event, because that can email real guests.

While the Google OAuth consent screen is in **Testing**, Google ends refresh tokens after **7 days**. Publish the app, or reconnect when the integration becomes disconnected.

## Setup in Google Cloud Console

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select a project. A project you already use for another Google connector is fine.
2. Open **APIs & Services → Library**, search for **Google Calendar API**, and enable it.
3. Open **APIs & Services → OAuth consent screen**. Choose External (or Internal for a Workspace). Add your Google account as a test user while the app is in Testing. Add the scopes that match the access you will choose:
   - Read only: `https://www.googleapis.com/auth/calendar.readonly`
   - Read and write: the scope above and `https://www.googleapis.com/auth/calendar.events`
4. Open **APIs & Services → Credentials → Create credentials → OAuth client ID**. Choose **Web application**.
5. Under **Authorized redirect URIs**, paste the redirect URL shown on the form. It is this install's `PUBLIC_URL` plus `/api/oauth/callback`.
6. Create the client. Copy the **client ID** and **client secret**.

## Save and connect

1. Create a Google Calendar integration. Fill in the client ID and client secret. Other fields are optional:
   - **Name** — a label in this install.
   - **Access** — read only (default) or read and write. Read only is enough for everything the connector does today.
   - **Calendars to sync** — one on each line: the calendar ID, the exact name, or `primary`. A name that several calendars have means all of them. Leave it empty to sync every calendar in the account's list. Calendars hidden in Google Calendar are not in that list. The ID is the safer choice, because a calendar chosen by name is no longer found after it is renamed, and its stored events are then removed.
   - **Days back** — default 30, at most 1,825.
   - **Days ahead** — default 365, at most 1,825.
2. Submit the form. The integration waits in `connecting`.
3. Start connect (`POST /api/integrations/{id}/connect`) and open the authorization URL.
4. Sign in and approve every requested permission. If one is left unticked, the integration goes to `error` and names the missing scope.
5. The browser shows **Connected** and the integration is `active`.

The connection test checks the granted scopes, reads the main calendar, and stores its address as the connected account. If the Google Calendar API is not enabled in the project, the test says so. A calendar named on the form that does not exist does not block the integration. It shows a warning that names it.

## What is stored

- `google-calendar.calendar` — every calendar in the account's list. `synced` tells whether its events are stored.
- `google-calendar.event` — the events of the synced calendars that touch the days chosen on the form. The stored id is `calendarId/id`, because the same event can be in several calendars.

| Case | What happens |
| --- | --- |
| Repeating events | Each event of the series is stored on its own, with `recurringEventId` naming the series. One that was moved keeps its first time in `originalStart`. |
| All-day events | `allDay` is true, and `startDate` and `endDate` hold the days. `endDate` is the day after the last day, as at Google. `start` and `end` are the midnights in the calendar's time zone, so all-day and timed events can be compared. |
| Time zones | `start` and `end` have an offset. `timeZone` names the zone the event was made in. |
| Cancelled events | They are removed: the record is soft-deleted, so an app that follows `changed_since` sees it. |
| Free time | An event marked as free in Google Calendar has `busy` false. |
| Private details | When the account may only see free/busy times of a calendar, the title and other details are empty. |

## Sync

After the account is connected, a backfill job reads every synced calendar inside the range. After that, a sync runs every 5 minutes and asks Google only for what changed, with one sync token for each calendar. You can start one with `POST /api/integrations/{id}/sync` and `{ "resource": "google-calendar.event", "mode": "incremental" }`.

A calendar is read in full again when Google no longer accepts its sync token, when its time zone or the form changed, and once a day. The daily read moves the end of the range forward, so repeating events keep appearing. The start of the range stays where it was: an event that only became old was not deleted at Google, so it is not removed here either. A full resync (`"mode": "full"`) starts the range again from today and removes events before it.

If Google refuses to show one calendar, the others are still synced. The refused one keeps its stored events, also after a full resync, and the integration shows a warning that names it. If one calendar fails for another reason, such as a server error, the others are still synced too, but the run counts as failed and is tried again.

## Read

An API key with `read` can use these paths. In every place that takes a calendar, use its id, its exact name, or `primary`. Percent-encode it in a path: a `#` is sent as `%23`. A name with a `/` does not work in a path, so use the id there. A name that several calendars have is refused, and the answer lists their ids.

- `GET /google-calendar-integration/{id}/account` — the connected address and its time zone
- `GET /google-calendar-integration/{id}/calendars` — the calendars, by name
- `GET /google-calendar-integration/{id}/events` — stored events in order of start time. Filters: `after`, `before`, `calendar`, `attendee`, `status`, `recurring_event_id`, `q`. Pages with `limit` and `cursor`.
- `GET /google-calendar-integration/{id}/calendars/{calendar_id}/events/{event_id}` — one stored event. `?live=true` reads Google.
- `GET /google-calendar-integration/{id}/free-busy` — live busy times of up to 50 calendars between `start` and `end`, and the times when all of them are free. `calendars` also takes the address of a person who shares free/busy times with the account.

A time is ISO 8601 with an offset, or a date. A date is a day in the time zone of the account's main calendar.

The agent guide at `/docs/agents.md` has workflows for finding a free time, seeing what is planned, and finding the meetings with a person.

## Quota and errors

Google allows 600 calls a minute for each user and 10,000 a minute for each project ([quota page](https://developers.google.com/workspace/calendar/api/guides/quota), checked 29 December 2026). A sync without changes makes one call for the calendar list and one for each synced calendar.

When Google limits the calls, or answers with a server error, the client tries again up to 3 times. After that an API call gets 429 `rate_limited` with `Retry-After`, or 503 `service_unavailable`, and a sync waits at least a minute before it goes on. A revoked grant is 409 `integration_disconnected`. A missing scope is 403 `provider_scope_missing` and names the scope.
