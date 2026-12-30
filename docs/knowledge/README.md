# How Universal Connectors behaves

These pages describe the product as the code works now. They are written for a person who does not need to read the code. Each page links to the files that do the work.

- [Who may do what](access.md) — setup, invites, removing a person, passwords, sign-in, sessions, and which screens and API calls need an account.
- [Web app](web.md) — pages, menu, dashboard, catalogue, and integration actions.
- [What runs by itself](background.md) — work the process starts without a person clicking anything, including the job worker.
- [Statuses](statuses.md) — job, API key, health, connection-test, and integration states.
- [Settings and environment variables](settings.md) — every setting the process and the tests read. No secret values.
- [Deployment](deployment.md) — Compose, the two services, one process and one port, backup, and HTTPS behind a proxy.
- [Connectors](connectors.md) — how a connector is loaded, what it may import, how its routes are mounted, and that this install ships Gmail, Google Calendar and QuickBooks Online.
- [Alerts](alerts.md) — the message to a chat tool when an integration stops working, and which addresses it may go to.
- [Webhooks](webhooks.md) — telling another system when stored records change: what is sent, the signature, retries, and when a webhook is turned off.
- [Stored records](records.md) — how provider items are stored, queried, searched, and caught up on.
- [Integrations](integrations.md) — saving connector settings and running a connection test.
- [Secrets](secrets.md) — how integration secrets are encrypted, and how master keys rotate.
- [API keys](api-keys.md) — creating, listing, rotating, and revoking keys.
- [Errors, request ids and paging](api-responses.md) — the one error shape, the list of error codes, `X-Request-Id`, and how lists page.
- [API documentation](api-docs.md) — what `/openapi.json`, `/docs`, `/redoc`, `/llms.txt` and `/docs/agents.md` cover, the docs of one integration, and what each operation must say.
- [MCP for AI agents](mcp.md) — the `/mcp` endpoint, its read tools, and which key an agent needs.
- [Idempotency-Key](idempotency.md) — how a retried write with the same key returns the first answer.
- [API call log](call-log.md) — what is recorded for each API call, who can read it, and how long it is kept.
- [Logs](logs.md) — JSON log lines, request, integration and job ids, and secret redaction.

The core app has no mail server and sends no email of its own. The Gmail connector can send, reply and forward through the connected Gmail account. See [Connectors](connectors.md).

The app can post to one webhook address when an integration stops working and when it works again. It is off until an admin saves an address. See [Alerts](alerts.md). It can also call other systems when stored records change, for each [webhook](webhooks.md) that an admin adds. Nothing is sent to a phone.

Three jobs repeat: the daily clean-up of the API call log, the daily clean-up of stored Idempotency-Key answers, and the daily clean-up of finished sync runs and jobs. Connector jobs with a schedule are queued when their interval has passed. Gmail also polls for new mail, and when Pub/Sub is set up it watches the mailbox and pulls notifications. Every other job runs only when something puts it on the queue, and only at or after the time stored on that job. See [What runs by itself](background.md).

This install ships the Gmail, Google Calendar and QuickBooks Online connectors, and the catalogue lists all three. Setup steps are in [`backend/app/connectors/gmail/README.md`](../../backend/app/connectors/gmail/README.md), [`backend/app/connectors/google_calendar/README.md`](../../backend/app/connectors/google_calendar/README.md) and [`backend/app/connectors/quickbooks/README.md`](../../backend/app/connectors/quickbooks/README.md).
