# Stored records

Every connector stores provider items in one `records` table. An app reads those stored rows. It does not call the provider for a list or a single item. Gmail stores `gmail.message` (filterable by threadId, from, to, subject, date, labelIds, isUnread and hasAttachments; searchable by subject and text body), `gmail.thread` and `gmail.label`. Google Calendar stores `google-calendar.calendar` (filterable by name, primary and synced; searchable by name) and `google-calendar.event` (filterable by calendarId, start, end, status, attendeeEmails, organizerEmail, recurringEventId and allDay; searchable by title, description and location). QuickBooks Online stores `quickbooks.invoice`, `quickbooks.bill`, `quickbooks.payment`, `quickbooks.customer`, `quickbooks.vendor`, `quickbooks.item` and `quickbooks.account`; [`resources.py`](../../backend/app/connectors/quickbooks/resources.py) lists the fields that can be filtered and searched. A Gmail write updates those stored records at once. See [`backend/app/store/models.py`](../../backend/app/store/models.py), [`backend/app/store/records.py`](../../backend/app/store/records.py), and [`backend/app/store/query.py`](../../backend/app/store/query.py).

## Write path

A connector writes through [`backend/app/kit/store.py`](../../backend/app/kit/store.py): `upsert`, `upsert_many`, `get`, `soft_delete`, and `soft_delete_many`. An upsert with the same data leaves `updated_at` unchanged. A soft delete sets `deleted_at` and keeps the row. During a connector job run, each insert, change, and delete is counted on that run. Each one can also call a [webhook](webhooks.md). A full resync soft-deletes live records the job did not write. See [What runs by itself](background.md). Deleting the integration removes its stored records. See [Integrations](integrations.md).

On start, each enabled connector's resource declarations are stored in `resource_schemas`, and Postgres indexes are created for the declared filterable fields and for full-text search. See [`backend/app/store/schemas.py`](../../backend/app/store/schemas.py).

## Read path

`GET /{slug}-integration/{id}/records/{resource}` lists stored records of one declared resource. `GET /{slug}-integration/{id}/records/{resource}/{external_id}` returns one record. Both paths need an API key with `read` and reach to that integration, the same as other connector paths. See [`backend/app/store/routes.py`](../../backend/app/store/routes.py) and [Who may do what](access.md).

A signed-in session, or an API key with `read` and reach to that integration, can use the same list and read on the management API: `GET /api/integrations/{id}/records/{resource}` and `GET /api/integrations/{id}/records/{resource}/{external_id}`. `GET /api/integrations/{id}/resources` lists the connector's resource types with the live record count, whether the resource is searchable, the declared field names, and the filterable fields with their types. These management paths still work when the integration is paused, disconnected, or in error, because they read stored rows and do not call the connector. See [`backend/app/store/management.py`](../../backend/app/store/management.py). The web Data tab uses these paths. See [Web app](web.md).

An `external_id` may contain `/`. The caller percent-encodes that slash as `%2F`. The read-one path accepts the rest of the address as the id, so `GET .../records/message/a%2Fb` returns the record whose `external_id` is `a/b`.

The list answer is `{ "items": [...], "next_cursor": "..." }`, like every [list](api-responses.md#lists). Each item has `id`, `external_id`, `data`, `updated_at`, `deleted_at`, and the other store fields.

By default the list hides deleted records and orders by `updated_at` then `id`, newest first.

### Filters

A filter names a declared filterable field.

- `field=value` means equal.
- `field[in]=a,b`, `field[gt]=value`, `field[gte]=value`, `field[lt]=value`, `field[lte]=value`, and `field[contains]=value` use the other operators.

`contains` on a string is a case-insensitive substring. On a string list, `contains` is the only allowed operator and means the list holds that value. `field=value` and `field[eq]=value` on a string list are 400 `invalid_request`.

A filter on a field the connector did not declare is 400 `invalid_request`. `details.allowed_fields` is the full list of declared filterable fields. An operator that the field type does not allow is also 400 `invalid_request`.

### Sort, fields, deleted rows, and catch-up

- `sort=field` orders by a declared field, ascending. `sort=-field` is descending. A string list field cannot be used as `sort`; that call is 400 `invalid_request`. A record that lacks the sort field comes last when the order is ascending and first when it is descending. Cursor paging still returns those records.
- `fields=subject,size` keeps only those keys inside `data`.
- `include_deleted=true` also returns deleted records.
- `changed_since` is an ISO-8601 time. The list then returns every record added, updated, or deleted at or after that time, oldest first, so a caller can page through and catch up. A deleted record in that list has `deleted_at` set and `data` left out (`null`).

### Search

`q` searches the text fields the connector declared as searchable, with Postgres full-text search and the `simple` configuration. `q` together with a filter returns records that match both.

`q` on a resource with no searchable field is 400 `invalid_request`.

## Query builder

Connectors that add their own read endpoints use `kit.store.parse_record_query`, `kit.store.list_records`, and `kit.store.get_record`. A `RecordQuery` names `Filter` values for declared fields. Those helpers run the same filters, search, and paging as the HTTP list. See [`backend/app/kit/store.py`](../../backend/app/kit/store.py). Gmail message lists map `from`, `to`, `subject`, `label`, `unread`, `has_attachment`, `thread_id`, `after`, `before` and `q` onto that query builder.
