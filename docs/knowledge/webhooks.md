# Webhooks

A webhook tells another system when stored records of one integration change, so that it need not poll with `changed_since`. An integration can have several. See [`backend/app/webhooks/`](../../backend/app/webhooks/).

A webhook has an address, one or more resource types of the connector, and one or more events: `record.added`, `record.updated` and `record.deleted`. A record that was deleted and comes back is `record.added`. Writing the same data again is not a change.

## What is sent

Each change is one `POST` with JSON. It has identifiers only, never the content of the record:

```json
{
  "id": "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d",
  "type": "record.added",
  "integration_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "resource_type": "message",
  "external_id": "m-1",
  "time": "2026-01-02T03:04:05+00:00"
}
```

`id` is the event id. The receiver reads the record with its own API key. See [Stored records](records.md).

Changes come from connector jobs and from connector calls that write records, such as archiving a Gmail message.

Nothing is sent for:

- the first load: any run of a job before the integration's first successful sync, and every backfill;
- a full resync, including the one that Gmail does by itself when its history is too old, and the records that it marks as deleted;
- changes while the webhook is off.

Google Calendar reads a calendar in full once a day and when its sync token has expired. That is not a full resync: only the records that really changed are sent. A calendar that is chosen later sends `record.added` for each of its events in the range.

The daily read of QuickBooks Online customers, vendors, items and accounts works the same way: only those that really changed are sent. When the QuickBooks sync has to read a kind of record in full because too much changed, or because the last sync was too long ago, nothing is sent for that kind, as in a full resync.

After a first load, a full resync or a time when the webhook was off, the receiver catches up by reading the records, with `changed_since` when it knows the time of its last event.

## Signature

Deliveries are signed as the [Standard Webhooks](https://www.standardwebhooks.com) specification says, so its libraries can check them. The headers are `webhook-id` (the event id), `webhook-timestamp` (when this try was sent, in seconds since 1970) and `webhook-signature`: `v1,` and the base64 of the HMAC-SHA256 of `{id}.{timestamp}.{body}`. The key is the part of the signing secret after `whsec_`, decoded from base64. A receiver refuses a timestamp that is more than 5 minutes away, which stops replays.

The steps, with an example in Python, are in the [API documentation](api-docs.md) of `POST /api/integrations/{integration_id}/webhooks`. The text is in [`backend/app/webhooks/signing.py`](../../backend/app/webhooks/signing.py), and the tests run its example.

Each webhook has its own secret. It is shown once, when the webhook is created. To replace it, create a new webhook and delete the old one.

## Delivery

An event is saved in the same transaction as the record, so a restart does not lose it. A [job](background.md#job-worker) sends the events of a webhook one by one, oldest first. A call may take 10 seconds in all, and only a 2xx answer counts.

Delivery is at least once. An event arrives twice when the receiver took it but its answer was lost, or when the process stopped before the answer was saved. The event id is the same, so the receiver can drop the second one.

After a failure, the same event is tried again after 1, 2, 4, 8, 16, 32 and 60 minutes. The later events of that webhook wait behind it. After 8 failed tries in a row the webhook is turned off, and the reason is shown. Turning it on again sends the events that waited, and then new ones.

Delivered events are kept for 7 days. So are the events that wait for a webhook that is off. The daily clean-up deletes them. See [What runs by itself](background.md#job-worker).

## The address

The rules are those of [alerts](alerts.md#the-address): `https` only, no private, loopback, link-local or reserved address, no redirects, and a check when it is saved and again for each delivery. `ALLOW_PRIVATE_WEBHOOKS=true` allows private addresses. See [Settings](settings.md).

The address can hold a token. It and the signing secret are [encrypted](secrets.md) with the data key of the integration. Only the host of the address is shown.

## Managing webhooks

The Webhooks tab of an integration adds a webhook, turns it on or off, deletes it, and lists its deliveries with their errors. See [`frontend/src/pages/IntegrationWebhooks.vue`](../../frontend/src/pages/IntegrationWebhooks.vue).

| Call | What it does |
| --- | --- |
| `GET /api/integrations/{id}/webhooks` | Lists the webhooks, whether each is on, how many events wait and when the next try is. |
| `POST /api/integrations/{id}/webhooks` | Creates one from `url`, `resource_types` and `events`. The answer has the signing secret, so it refuses `Idempotency-Key`. |
| `PATCH /api/integrations/{id}/webhooks/{webhook_id}` | Turns it on or off with `enabled`. |
| `DELETE /api/integrations/{id}/webhooks/{webhook_id}` | Deletes it. Events that wait are dropped. |
| `GET /api/integrations/{id}/webhooks/{webhook_id}/deliveries` | Lists its events, newest first, with the status, the number of tries and the latest error. |

The two lists need `read`, and the others need `manage`, with reach to the integration. Deleting the integration deletes its webhooks.
