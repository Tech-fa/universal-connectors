# Gmail connector

Connect one Gmail account to this install. Only the Google OAuth client ID and client secret are needed to start. After you approve access at Google, the integration stores the connected address. One integration holds one Gmail account. Reconnecting a different address is refused.

While the Google OAuth consent screen is in **Testing**, Google ends refresh tokens after **7 days**. Publish the app, or reconnect when the integration becomes disconnected.

## Setup in Google Cloud Console

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Open **APIs & Services → Library**, search for **Gmail API**, and enable it.
3. Open **APIs & Services → OAuth consent screen**. Choose External (or Internal for a Workspace). Add your Google account as a test user while the app is in Testing. Add the scopes that match the access you will choose:
   - Read only: `gmail.readonly`
   - Read and write: `gmail.modify` and `gmail.send`
4. Open **APIs & Services → Credentials → Create credentials → OAuth client ID**. Choose **Web application**.
5. Under **Authorized redirect URIs**, paste the redirect URL shown on the Gmail form. It is this install's `PUBLIC_URL` plus `/api/oauth/callback`.
6. Create the client. Copy the **client ID** and **client secret**.

## Save and connect

1. Create a Gmail integration. Fill in the client ID and client secret. Other fields are optional:
   - **Name** — a label in this install.
   - **Access** — read only (default) or read and write.
   - **Labels to sync** — leave empty to sync every label except SPAM and TRASH.
   - **Backfill** — since a date, the last N messages, or the last 30 days (default).
   - **Polling interval** — minutes between checks. Default 1.
   - **Pub/Sub** (optional) — Google Cloud project ID, topic `projects/<project>/topics/<topic>`, pull subscription, and a service-account JSON file.
2. Submit the form. The integration waits in `connecting`.
3. Start connect (`POST /api/integrations/{id}/connect`) and open the authorization URL.
4. Sign in with the Gmail account and approve every requested permission. If a permission is left unticked, the integration goes to `error` and names the missing scope.
5. Google asks for offline access and always shows the consent screen, so a refresh token is issued.
6. After a successful callback the browser shows **Connected** and the integration is `active`. Read the connected address with `GET /gmail-integration/{id}/account` (API key). The same address is kept if you reconnect the same account. Reconnecting a different address is refused: the browser shows **Could not connect**, `last_error` names both addresses, and the first account stays connected.

## Optional Pub/Sub

Pub/Sub is not required to connect. If you fill it in later:

1. In the same Google Cloud project, open **Pub/Sub → Topics** and create a topic.
2. Create a **pull** subscription on that topic.
3. Create a service account, grant it Pub/Sub subscribe rights, and download the JSON key.
4. Save the project ID, topic, subscription, and JSON file on the form.

The connection test reads the Gmail profile through the Gmail client. A passing test returns the connected address and the mailbox message count.

After the account is connected, a backfill job loads mail into the store as `gmail.message`, `gmail.thread` and `gmail.label`. It follows the form: since a date, the last N messages, or the last days (30 by default), and only the chosen labels. SPAM and TRASH are left out unless those labels were chosen. Messages are fetched in batches of at most 50. Attachment names and sizes are stored; the files are not. The integration page shows how many messages are done out of the total.

After backfill, an incremental sync reads Gmail history from the saved `historyId`. New messages are stored, deleted messages are soft-deleted, and label changes update the stored message. A message moved to SPAM, TRASH, or another excluded label is soft-deleted, and comes back if it is moved out. Threads and labels are updated to match. If Gmail says the `historyId` is too old, the job resyncs in-scope mail without the original backfill window, including deletions. After backfill, that incremental sync runs every polling interval (default 1 minute). You can also start it with `POST /api/integrations/{id}/sync` and `{ "resource": "gmail.message", "mode": "incremental" }`.

## Write mail

An API key with `write` can send, reply, forward, manage drafts and change labels when the integration has read and write access. A read-only integration answers 403 `provider_scope_missing`. The server builds the MIME message. Attachments are standard base64. The finished message is at most 25 MB. Send, reply, reply-all, forward and draft send each send a real email. Send an `Idempotency-Key` so a retry does not send twice. If Gmail does not confirm a send, check Sent before sending again. The agent guide at `/docs/agents.md` has workflows for finding unread mail, reading a thread, replying, sending with an attachment, and labelling and archiving.

- `POST /gmail-integration/{id}/messages/send`
- `POST /gmail-integration/{id}/messages/{mid}/reply` and `/reply-all`
- `POST /gmail-integration/{id}/messages/{mid}/forward`
- `GET|POST /gmail-integration/{id}/drafts`, `PATCH|DELETE /gmail-integration/{id}/drafts/{did}`, `POST .../drafts/{did}/send`
- `POST /gmail-integration/{id}/messages/{mid}/modify`, and the shortcuts `mark-read`, `mark-unread`, `archive`, `star`, `unstar`, `trash` and `untrash`
- `POST /gmail-integration/{id}/labels`, `PATCH|DELETE /gmail-integration/{id}/labels/{lid}`

## Read mail

An API key with `read` can use these paths. Stored lists may stay unchanged until the next successful sync. Without Pub/Sub that sync runs every polling interval (default 1 minute). With Pub/Sub, a notification starts the sync.

- `GET /gmail-integration/{id}/profile` — live mailbox profile
- `GET /gmail-integration/{id}/messages` — stored messages. Filters: `from`, `to`, `subject`, `label` (id or name), `unread`, `has_attachment`, `thread_id`, `after`, `before`, `q`. Pages with `limit` and `cursor`.
- `GET /gmail-integration/{id}/messages/{mid}` — stored message. `?live=true` reads Gmail.
- `GET /gmail-integration/{id}/messages/{mid}/raw` — RFC 822 from Gmail
- `GET /gmail-integration/{id}/messages/{mid}/attachments/{aid}` — streamed download from Gmail
- `GET /gmail-integration/{id}/threads` and `GET /gmail-integration/{id}/threads/{tid}` — stored threads
- `GET /gmail-integration/{id}/labels` — stored labels
- `GET /gmail-integration/{id}/search?q=` — live Gmail search

If any Pub/Sub field is filled in, the test also checks that the topic exists, that the pull subscription exists, and that `gmail-api-push@system.gserviceaccount.com` may publish to the topic. Each failure has its own fix hint. A failed Pub/Sub check does not block the integration: the test still passes, the integration stays usable, and the result carries a warning. Until Pub/Sub works, the connector polls on the polling interval.

When Pub/Sub is filled in, Gmail calls `users.watch` on the topic and renews that watch every day. A watch lasts 7 days. Notifications are read from the pull subscription, so this install does not need a public address. A notification only starts an incremental sync. Several notifications close together start one sync. A notification is acknowledged only after that sync is queued; until then Pub/Sub delivers it again. While the watch is healthy and the pull subscription can be read, polling drops to an hourly catch-up so nothing is missed. A failed watch, a missing pull subscription, or a failed pull falls back to the form interval and shows a warning on the dashboard. Pausing or deleting the integration calls `users.stop`.

## Quota and errors

All Gmail calls go through one client. Google's quota page, checked on 28 December 2026 (page last updated 12 December 2026), sets **6,000 quota units per user per minute**. Method costs used by the client:

| Method | Quota units |
| --- | --- |
| `getProfile` | 1 |
| `messages.list` | 5 |
| `history.list` | 2 |
| `watch` | 100 |
| `stop` | 50 |
| `messages.get` | 20, or 60 when `format` is `full`, `raw`, or `html` |
| `messages.send` | 100 |
| `labels.list` / `labels.get` | 1 |
| `messages.attachments.get` | 5 |

The specification named 250 units per user per second and 5 units for `messages.get`. Google's current numbers above are the ones this client uses. The limiter lives in memory. Syncs may use at most 80% of the per-user limit. Interactive API calls go ahead of syncs.

A Gmail 429 or quota error is retried with backoff, up to 3 retries on an API call, then the answer is 429 `rate_limited` with `Retry-After`. A revoked or invalid grant marks the integration `disconnected` (`integration_disconnected`) with a reconnect hint. A missing scope is 403 `provider_scope_missing` and names the scope to add. An unknown message or attachment is 404 `not_found`.
