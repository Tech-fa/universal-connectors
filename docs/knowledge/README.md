# How Universal Connectors behaves

These pages describe the product as the code works now. They are written for a person who does not need to read the code. Each page links to the files that do the work.

- [Who may do what](access.md) — setup, sign-in, sessions, and which screens and API calls need an account.
- [What runs by itself](background.md) — work the process starts without a person clicking anything, including the job worker.
- [Statuses](statuses.md) — job, API key, health, connection-test, and integration states.
- [Settings and environment variables](settings.md) — every setting the process and the tests read. No secret values.
- [Connectors](connectors.md) — how a connector is loaded, what it may import, how its routes are mounted, and that this install ships none.
- [Integrations](integrations.md) — saving connector settings and running a connection test.
- [Secrets](secrets.md) — how integration secrets are encrypted, and how master keys rotate.
- [API keys](api-keys.md) — creating, listing, rotating, and revoking keys.

The app sends no email. There is no mail server setting and no code that sends a message.

The app sends no notification. Nothing posts to a chat, a webhook, or a phone.

There is no recurring schedule. Jobs run only when something puts them on the queue, and only at or after the time stored on that job.

This install ships no connector. The catalogue is empty until a connector package is added.
