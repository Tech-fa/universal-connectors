# Web app

A signed-in person uses the Vue app to see integrations, start a connector, manage API keys, and read the activity log. Vue Router uses history mode, so a reload of an address opens the same page. Pinia holds session, connector, integration and API key state. See [`frontend/src/router/index.ts`](../../frontend/src/router/index.ts), [`frontend/src/layouts/AppLayout.vue`](../../frontend/src/layouts/AppLayout.vue), and [`frontend/src/main.ts`](../../frontend/src/main.ts).

The server returns `index.html` for these addresses. Sign-in, joining with an invite, and first-run setup sit outside the signed-in layout. See [Who may do what](access.md).

## Pages

| Address | Page |
| --- | --- |
| `/sign-in` | Sign in. |
| `/invite` | Join with an invite link: choose a password. |
| `/` | Dashboard: the first-run checklist on a new install, integration counts by status, recent errors and warnings with the reason and the fix hint, and a list of integrations. |
| `/connectors` | Catalogue of enabled connectors, each with a Start button. |
| `/connectors/{slug}/start` | Start an integration. The form is drawn from the connector schema. |
| `/integrations/{id}` | One integration: status and status history, sync runs with counts, errors and hints, stored data, API examples, API calls made to it, and [webhooks](webhooks.md). |
| `/integrations/{id}/edit` | Edit an integration. The same schema form is used, with saved secrets shown as set. |
| `/keys` | API keys: create, list, revoke and rotate. A new key is shown once. |
| `/people` | People: who has an account, open invites, invite and remove. |
| `/account` | Your account: change your password. It opens from your email at the top. |
| `/activity` | Activity log. |
| `/alerts` | [Alerts](alerts.md): the webhook address, a test, and how the latest message went. |

The signed-in menu has Dashboard, Connectors, API keys, People, Activity and Alerts. Integrations are opened from the dashboard or the catalogue.

Every page shows a loading message, an empty message, or the API error `message` and `hint`. Status text and colour come from [`frontend/src/status.ts`](../../frontend/src/status.ts). The layout works at 390px wide: the menu opens from a Menu button. Controls are buttons, links and fields, so they work with the keyboard.

## First-run checklist

The dashboard of a new install starts with four steps. Each one ticks itself off, in any order, from what is really there. Nothing is ticked by hand.

| Step | Done when | Button |
| --- | --- | --- |
| Set the public address | The host of `PUBLIC_URL` is not `localhost`, `127.0.0.1` or `::1`. | The [settings page](settings.md#required-to-start) on GitHub, because `PUBLIC_URL` is set outside the app. |
| Connect the first integration | An integration is or was `active`. Pausing it or a later error does not undo the step. Deleting the only integration does. | Connectors |
| Make the first API key | An API key was made, also when it is revoked by now. Removing the person who made the only key undoes the step. | API keys |
| Make the first call | The [call log](call-log.md) has a call made with an API key and answered with a 2xx status. Any call counts. | The API tab of the integration, or Connectors when no integration is active |

The last step shows a curl command with Copy when an integration is active and a key exists. The command is for the oldest active integration. It comes from that [integration's OpenAPI document](api-docs.md#the-docs-of-one-integration), so it has the public address and the integration id, with `YOUR_API_KEY` in place of the key. It lists stored records when the connector has any.

The app looks again when the person returns to the window. The time of the first call is saved when the checklist first sees it, because the call log is cleared.

The checklist is hidden when all four steps are done. **Dismiss for everyone** hides it for every admin of the install, and there is no way to bring it back. An install that stays on `localhost` never finishes the first step, so it is dismissed instead.

The page reads `GET /api/first-run` and dismisses with `POST /api/first-run/dismiss`. See [`backend/app/first_run.py`](../../backend/app/first_run.py) and [`frontend/src/components/FirstRun.vue`](../../frontend/src/components/FirstRun.vue).

## API keys page

On `/keys` a person can create a key, copy it while the one-time window is open, revoke a key after confirming, or rotate a key after choosing how many days the old key keeps working. The one-time window stays until **I have saved it**. See [API keys](api-keys.md).

## Integration form

[`frontend/src/components/SchemaForm.vue`](../../frontend/src/components/SchemaForm.vue) draws every field from the connector form schema: text, secret, textarea, number, boolean, select, multi-select, date and JSON file. Steps come from the schema. Help text may include links, lists, bold and code; other markup is removed, and links open in a new tab. Checks run while typing. A 422 `validation_failed` answer puts each `details` message on its field, and a field error on another step opens that step. Each message is tied to its control with `aria-describedby`. A saved secret shows as set, with the last four characters when the API returned them, and a Replace button. Saving without Replace leaves that secret out of the request. A JSON file is read in the browser; the form then shows only the file name. A file already saved on the integration shows as Saved file, without the JSON. The page offers Save draft, Save and test, and, for an OAuth connector, Connect or Reconnect, plus the redirect address with a Copy button. Leaving with unsaved changes asks first. See [`frontend/src/pages/IntegrationForm.vue`](../../frontend/src/pages/IntegrationForm.vue) and [Integrations](integrations.md).

## Integration actions

On `/integrations/{id}` a person can pause, resume, sync now, test the connection, reconnect an OAuth account, edit, or delete. Delete asks for confirmation first. After delete is accepted, the app returns to the dashboard. If the integration address is opened while the job is still removing it, the page shows deleting, and pause, resume, sync, test, reconnect, edit and delete are not offered. Sync now starts an incremental run of the connector's first declared resource. After a passing Gmail test, the page shows the connected address and message count. While a backfill is running, and after it finishes, the Status tab and the Sync runs list show progress as done / total. A Pub/Sub warning from that test is shown with its fix hint, and the integration stays usable. A later watch-renewal warning is also shown with its fix hint, and the dashboard lists it under recent errors. A warning that an integration's secrets could not be read is shown the same way. After OAuth, the provider returns the browser to `/api/oauth/callback`, which shows Connected or Could not connect. The Status tab lists status changes with the reason and the fix hint. The Sync runs tab lists each run's times, record counts, progress, error and hint. The API tab lists the calls made to this integration and shows curl commands to copy. Each of the status, sync-run and call lists has an Errors only filter. See [Integrations](integrations.md).

## Data tab

The Data tab on `/integrations/{id}` lists that integration's stored records. Each resource type is a button with its live record count. The chosen type, the search text, and the filters stay in the address, so the view can be shared: `?tab=data&type=message&q=hello&subject[contains]=Al`. See [`frontend/src/pages/IntegrationData.vue`](../../frontend/src/pages/IntegrationData.vue).

The table columns are the first five declared fields of that resource. Filters are built from the declared filterable fields and their types: a string or string list uses `contains`, and a number, boolean, or datetime uses equality. Search is offered only when the resource declares searchable fields. Load more asks for the next cursor page.

Opening a record shows its full JSON as formatted text, never as HTML. Copy puts that JSON on the clipboard. Records cannot be changed from this tab. The page reads `GET /api/integrations/{id}/resources`, `GET /api/integrations/{id}/records/{resource}`, and `GET /api/integrations/{id}/records/{resource}/{external_id}`. See [Stored records](records.md).

## Webhooks tab

The Webhooks tab on `/integrations/{id}` adds a webhook with an address, resource types and events. The signing secret is shown once, with Copy, until **I have saved it**. Each webhook shows its host, whether it is on, how many events wait, and the next try or why the app turned it off. **Show deliveries** lists its events with the result, the number of tries and the error. Deleting asks first. See [Webhooks](webhooks.md) and [`frontend/src/pages/IntegrationWebhooks.vue`](../../frontend/src/pages/IntegrationWebhooks.vue).

## API tab

The API tab on `/integrations/{id}` shows one curl command for each endpoint of the integration, and one for each resource on the record endpoints. An endpoint without a command is still listed, with the reason: reading one record needs a stored record, so its command appears after the first sync. Copy puts the command on the clipboard. The person then replaces `YOUR_API_KEY` with an API key that reaches the integration. The tab links to the API keys page, and to the docs of the integration, which open in a new tab. The commands come from the integration's OpenAPI document. The same tab also lists the API calls made to this integration, with an Errors only filter. See [`frontend/src/pages/IntegrationApi.vue`](../../frontend/src/pages/IntegrationApi.vue), [`frontend/src/components/IntegrationActivity.vue`](../../frontend/src/components/IntegrationActivity.vue), and [API documentation](api-docs.md#the-docs-of-one-integration).
