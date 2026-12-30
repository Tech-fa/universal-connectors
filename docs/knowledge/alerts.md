# Alerts

The app can post a message to a chat tool when an integration stops working, and one when it works again. Alerts are off until an admin saves a webhook address. There is one address for the whole install. See [`backend/app/alerts/`](../../backend/app/alerts/).

## When a message is sent

An integration stops working when its [status](statuses.md) becomes `error` or `disconnected`. That starts one incident.

- The alert is sent after 5 minutes. If the integration is `active` again before that, nothing is sent.
- Until the integration is `active` again, it is one incident and gets one alert, also when the status moves between `error`, `connecting` and `disconnected`. The alert has the latest reason.
- When the integration is `active` again after an alert, one recovery message is sent at once. If the alert was refused every time, no recovery message is sent.
- If the integration breaks again before the recovery message could be sent, that message is dropped, and the new failure gets its own alert after 5 minutes. If the new failure is over before that, the recovery message is sent then.
- Pausing the integration before the alert was sent ends the incident without a message. Pausing it after the alert keeps the incident, and resuming it sends the recovery message. Deleting the integration ends the incident.
- An integration that stopped working before alerts were turned on is not reported.

The message has the name of the integration, the connector, the status, the reason, what to do, and a link to its page under `PUBLIC_URL`. Known secrets in the reason and the hint are replaced with `[redacted]`. Text such as `@channel` does not notify anyone, because an invisible character breaks the mention. A long name, reason or hint is cut.

## Delivery

Each message is a job on the [job queue](background.md#job-worker). The alert is saved in the same transaction as the status change, so a restart does not lose it.

A call may take 10 seconds in all. Only a 2xx answer counts. After a failure the message is tried again after 1, 2, 4, 8, 16, 32 and 60 minutes, 8 tries in all, and is then given up. The Alerts page shows why the latest message was not accepted.

A message that is saved as sent is not sent again after a restart. A message can arrive twice only when nobody can know whether it arrived: the receiver took it but did not answer in time, the connection broke before the answer, or the process stopped before the answer was saved. It is then sent again, because losing it would be worse.

The message is a `POST` with JSON. It is `{"text": "…"}`, which Slack, Mattermost and Google Chat accept, or `{"content": "…"}` for a Discord address. A Discord address that ends in `/slack` gets the first form.

## The address

The address must be `https`. Its host is looked up for each message, and a message goes only to an address that was checked. An address that leads to a private, loopback, link-local or otherwise reserved network is refused, when it is saved and again for each message. Redirects are not followed, and `HTTP_PROXY` and `HTTPS_PROXY` are not used. See [`backend/app/outbound.py`](../../backend/app/outbound.py), which other features that call an address chosen by a person must use too.

`ALLOW_PRIVATE_WEBHOOKS=true` allows private addresses, over `http` too, for a chat server on the same network. Link-local addresses and the other known addresses where cloud servers hand out credentials stay refused. See [Settings](settings.md).

The address often holds a token, so it is a secret: it is [encrypted](secrets.md#secrets-of-the-install), and only its host is ever shown.

## Managing alerts

The `/alerts` page saves or replaces the address, sends a test alert, and turns alerts off. Turning them off deletes the address and drops the messages that wait. See [`frontend/src/pages/AlertsPage.vue`](../../frontend/src/pages/AlertsPage.vue).

| Call | What it does |
| --- | --- |
| `GET /api/alerts` | Whether alerts are on, the host, when a message was last accepted, and the latest error. |
| `PUT /api/alerts` | Saves `webhook_url`. |
| `DELETE /api/alerts` | Turns alerts off. |
| `POST /api/alerts/test` | Sends a test message now, once, and returns `{ok, message, hint}`. It is not tried again. |

Who may call them is in [Who may do what](access.md).
