# Web app

A signed-in person uses the Vue app to see integrations, start a connector, manage API keys, and read the activity log. Vue Router uses history mode, so a reload of an address opens the same page. Pinia holds session, connector, integration and API key state. See [`frontend/src/router/index.ts`](../../frontend/src/router/index.ts), [`frontend/src/layouts/AppLayout.vue`](../../frontend/src/layouts/AppLayout.vue), and [`frontend/src/main.ts`](../../frontend/src/main.ts).

The server returns `index.html` for these addresses. Sign-in and first-run setup sit outside the signed-in layout. See [Who may do what](access.md).

## Pages

| Address | Page |
| --- | --- |
| `/sign-in` | Sign in. |
| `/` | Dashboard: integration counts by status, recent errors with the reason and the fix hint, and a list of integrations. |
| `/connectors` | Catalogue of enabled connectors, each with a Start button. |
| `/connectors/{slug}/start` | Start an integration. The form is drawn from the connector schema. |
| `/integrations/{id}` | One integration: status and status history, sync runs with counts, errors and hints, stored data, API examples, and API calls made to it. |
| `/integrations/{id}/edit` | Edit an integration. The same schema form is used, with saved secrets shown as set. |
| `/keys` | API keys: create, list, revoke and rotate. A new key is shown once. |
| `/activity` | Activity log. |

The signed-in menu has Dashboard, Connectors, API keys and Activity. Integrations are opened from the dashboard or the catalogue.

Every page shows a loading message, an empty message, or the API error `message` and `hint`. Status text and colour come from [`frontend/src/status.ts`](../../frontend/src/status.ts). The layout works at 390px wide: the menu opens from a Menu button. Controls are buttons, links and fields, so they work with the keyboard.

## API keys page

On `/keys` a person can create a key, copy it while the one-time window is open, revoke a key after confirming, or rotate a key after choosing how many days the old key keeps working. The one-time window stays until **I have saved it**. See [API keys](api-keys.md).

## Integration form

[`frontend/src/components/SchemaForm.vue`](../../frontend/src/components/SchemaForm.vue) draws every field from the connector form schema: text, secret, textarea, number, boolean, select, multi-select, date and JSON file. Steps come from the schema. Help text may include links, lists, bold and code; other markup is removed, and links open in a new tab. Checks run while typing. A 422 `validation_failed` answer puts each `details` message on its field, and a field error on another step opens that step. Each message is tied to its control with `aria-describedby`. A saved secret shows as set, with the last four characters when the API returned them, and a Replace button. Saving without Replace leaves that secret out of the request. A JSON file is read in the browser; the form then shows only the file name. A file already saved on the integration shows as Saved file, without the JSON. The page offers Save draft, Save and test, and, for an OAuth connector, Connect or Reconnect, plus the redirect address with a Copy button. Leaving with unsaved changes asks first. See [`frontend/src/pages/IntegrationForm.vue`](../../frontend/src/pages/IntegrationForm.vue) and [Integrations](integrations.md).

## Integration actions

On `/integrations/{id}` a person can pause, resume, sync now, test the connection, reconnect an OAuth account, edit, or delete. Delete asks for confirmation first. After delete is accepted, the app returns to the dashboard. If the integration address is opened while the job is still removing it, the page shows deleting, and pause, resume, sync, test, reconnect, edit and delete are not offered. Sync now starts an incremental run of the connector's first declared resource. After a passing Gmail test, the page shows the connected address and message count. While a backfill is running, and after it finishes, the Status tab and the Sync runs list show progress as done / total. A Pub/Sub warning from that test is shown with its fix hint, and the integration stays usable. After OAuth, the provider returns the browser to `/api/oauth/callback`, which shows Connected or Could not connect. The Status tab lists status changes with the reason and the fix hint. The Sync runs tab lists each run's times, record counts, progress, error and hint. The API tab lists the calls made to this integration and shows curl commands to copy. Each of the status, sync-run and call lists has an Errors only filter. See [Integrations](integrations.md).

## Data tab

The Data tab on `/integrations/{id}` lists that integration's stored records. Each resource type is a button with its live record count. The chosen type, the search text, and the filters stay in the address, so the view can be shared: `?tab=data&type=message&q=hello&subject[contains]=Al`. See [`frontend/src/pages/IntegrationData.vue`](../../frontend/src/pages/IntegrationData.vue).

The table columns are the first five declared fields of that resource. Filters are built from the declared filterable fields and their types: a string or string list uses `contains`, and a number, boolean, or datetime uses equality. Search is offered only when the resource declares searchable fields. Load more asks for the next cursor page.

Opening a record shows its full JSON as formatted text, never as HTML. Copy puts that JSON on the clipboard. Records cannot be changed from this tab. The page reads `GET /api/integrations/{id}/resources`, `GET /api/integrations/{id}/records/{resource}`, and `GET /api/integrations/{id}/records/{resource}/{external_id}`. See [Stored records](records.md).

## API tab

The API tab on `/integrations/{id}` shows one curl command for each endpoint of the integration, and one for each resource on the record endpoints. An endpoint without a command is still listed, with the reason: reading one record needs a stored record, so its command appears after the first sync. Copy puts the command on the clipboard. The person then replaces `YOUR_API_KEY` with an API key that reaches the integration. The tab links to the API keys page, and to the docs of the integration, which open in a new tab. The commands come from the integration's OpenAPI document. The same tab also lists the API calls made to this integration, with an Errors only filter. See [`frontend/src/pages/IntegrationApi.vue`](../../frontend/src/pages/IntegrationApi.vue), [`frontend/src/components/IntegrationActivity.vue`](../../frontend/src/components/IntegrationActivity.vue), and [API documentation](api-docs.md#the-docs-of-one-integration).
