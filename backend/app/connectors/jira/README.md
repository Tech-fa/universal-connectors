# Jira connector

Connect one Jira Cloud site to this install and read its projects, issues, comments and sprints: what is planned, blocked or done.

This connector only reads. Its client can send nothing but `GET` requests, and a test checks that. It does not change issues or read attachments, and it does not support Jira Data Center.

## Before you start

You need the address of the site, such as `example.atlassian.net`, and an Atlassian account that can see the projects. The connector sees what that account sees, no more.

## Create an API token

1. Sign in as that account and open [API tokens](https://id.atlassian.com/manage-profile/security/api-tokens).
2. Create an API token **with scopes**. Give it a name and an expiry date. The longest is 365 days.
3. Select **Jira** as the app.
4. Select these scopes. The first two are classic scopes, and the others are granular ones:
   - `read:jira-user`
   - `read:jira-work`
   - `read:board-scope:jira-software`
   - `read:project:jira`
   - `read:sprint:jira-software`
5. Create the token and copy it. Atlassian shows it only once.

Put the expiry date in your calendar. When the token ends, the integration shows an error. Then create a new token and save it on the integration.

## Save the form

- **Site address** — `example.atlassian.net`, or any address copied from the browser while Jira is open. Only addresses that end in `.atlassian.net` are accepted.
- **Account email** — the email address of the account that made the token.
- **API token** — the token from step 5.
- **Projects to sync** — project keys, such as `WEB, OPS`. Empty means every project that the account sees.

When you save, the connector checks the site, the token, its scopes and the projects. A problem is shown on the field that causes it. Otherwise the integration is `active`, and the first load starts. If you correct a mistake, the first load starts within 5 minutes.

## First call

Create an API key with `read`, then list the issues that are in progress:

```sh
curl -G -H "Authorization: Bearer $API_KEY" \
  "$PUBLIC_URL/jira-integration/$INTEGRATION_ID/issues" \
  -d project=WEB -d status_category=in_progress
```

```json
{
  "items": [
    {
      "id": "10012",
      "key": "WEB-12",
      "summary": "Renew the certificate",
      "status": "In Progress",
      "assigneeName": "Ana Ruiz",
      "links": [{ "relation": "is blocked by", "key": "WEB-7", "status": "To Do" }],
      "customFields": [{ "name": "Story points", "value": "5" }]
    }
  ],
  "next_cursor": null
}
```

The real answer has more fields. `/docs` lists them all.

## What is stored

`jira.project`, `jira.issue`, `jira.comment` and `jira.sprint`.

| Case | What happens |
| --- | --- |
| Rich text | Descriptions, comments and rich custom fields become plain text. Lists, tables, links, mentions and dates stay readable. |
| Custom fields | Each issue has those with a value, with the name that Jira shows and the value as text. |
| Status | `status` is the name in Jira. `statusCategory` is `todo`, `in_progress` or `done`, and is the same for every project. |
| Moved issue | It keeps its `id` and comments, and gets its new key. If it moves to a project that is not synced, it is removed. |
| Deleted issue | It is soft-deleted with its comments, so an app that follows `changed_since` sees it. |
| Restricted comments | They are stored when the account sees them, with the role or group in `restrictedTo`. An internal note of Jira Service Management has `Internal note` there. Use an account that does not see them to leave them out. |
| Archived | Archived issues and projects are removed, like deleted ones. |
| No sprints | A project without sprints has none. The rest works the same. |
| Left out | Attachments, work logs, votes and watchers are not stored. |

## Sync

A sync runs every 15 minutes. It reads the projects, boards and sprints, and the issues that changed, with their comments. On a site with more than 100 boards, sprints are read once an hour. Once an hour it also asks for the ids of all issues, 5,000 in a call. It removes the issues that are gone and adds those that are new to the account.

Jira does not count it as a change of an issue when a custom field, a status or a person gets another name. The new name is there after the issue changes, or after a full resync. A project key that changes is noticed, and every issue is read again. Linked issues and parents are shown as they are stored now.

When Jira cannot answer for one issue, the others are still synced. The integration shows a warning, and each sync tries that issue again. It also shows a warning when a chosen project is gone. When no project is left, the sync fails and nothing is deleted.

To start a sync by hand, send `jira.project` as the `resource`. It reads everything above, not only the projects:

```sh
curl -X POST -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  "$PUBLIC_URL/api/integrations/$INTEGRATION_ID/sync" \
  -d '{"resource": "jira.project", "mode": "incremental"}'
```

This call needs a key with `manage`.

## Read

An API key with `read` can use these paths under `/jira-integration/{id}`:

| Path | Filters |
| --- | --- |
| `/issues` | `project`, `status`, `status_category`, `type`, `assignee`, `sprint`, `label`, `parent`, `updated_after`, `updated_before`, `q`, `sort` |
| `/comments` | `issue`, `project`, `author`, `q`, `sort` |
| `/sprints` | `state`, `board`, `q` |
| `/projects` | `q` |

Each list pages with `limit` and `cursor`. Add an id to read one record. `/issues/{issue}` takes a key or an id, and `?live=true` reads a stored issue again from Jira. `project` takes a key or an id, `sprint` an id or the exact name, and `assignee` an email address, an account id, the exact name or `unassigned`. An unknown parameter, project or sprint is refused, so that mistake does not look like an empty result.

The agent guide at `/docs/agents.md` has workflows for the current sprint, a blocked issue, and what changed in a project.

## Limits and errors

Jira allows an API token about 100 reads a second on paid plans and 25 on Free ([rate limits](https://developer.atlassian.com/cloud/jira/platform/rate-limiting/), checked 30 December 2026).

| What happened | API call | Sync |
| --- | --- | --- |
| Jira limits the calls | 429 `rate_limited` with `Retry-After` | Waits as long as Jira asks, or a minute |
| Jira does not answer after 3 more tries | 503 `service_unavailable` | Tried again later |
| The token was revoked or expired | 409 `integration_disconnected` | Tried again, then the integration shows the error |
| A scope is missing | 403 `provider_scope_missing` | Tried again, then the integration shows the error |

The connector finds the id of the site at `https://<site>.atlassian.net/_edge/tenant_info`, as [Atlassian describes](https://support.atlassian.com/jira/kb/retrieve-my-atlassian-sites-cloud-id/). It sends no token there. Atlassian does not promise to keep that address. If it goes away, the integration shows that there is no such site.

Deleting the integration does not end the token. Revoke it in your Atlassian account too.
