# GitHub connector

Connect repositories on GitHub to this install and read their issues, pull requests, comments and releases. An agent can then match a customer's message or a meeting to the issue or release that it is about.

This connector only reads. Its client can send nothing but `GET` requests, and a test checks that. It does not read code or GitHub Actions, and it works with github.com, not with GitHub Enterprise Server.

## Create a token

1. Sign in to GitHub and open [New fine-grained personal access token](https://github.com/settings/personal-access-tokens/new).
2. Give it a name and an expiration date.
3. **Resource owner:** select the person or organization that owns the repositories. One token works for one owner. For repositories of two owners, add two integrations.
4. **Repository access:** select **Only select repositories**, and choose the ones to sync.
5. **Permissions:** give **Read-only** access to these repository permissions, and nothing else:
   - Contents (for releases)
   - Issues
   - Metadata (GitHub adds it by itself)
   - Pull requests
6. Generate the token and copy it. GitHub shows it only once.

An organization may have to approve the token before it can read private repositories. Until then, those repositories look as if they do not exist.

Put the expiration date in your calendar. When the token ends, the integration shows an error that says so. Then create a new token and save it on the integration.

## Save the form

- **Fine-grained personal access token** — the token from step 6.
- **Repositories to sync** — names such as `octo-org/website`, or addresses copied from the browser, separated by commas or line breaks.

When you save, the connector checks the token, its permissions and the names. A wrong token, a missing permission or a wrong name is shown on its field. Otherwise the integration is `active`, and the first load starts. If only some of the repositories can be read, those are synced, and a warning names the others.

## First call

Create an API key with `read`, then list the open issues of a repository:

```sh
curl -G -H "Authorization: Bearer $API_KEY" \
  "$PUBLIC_URL/github-integration/$INTEGRATION_ID/issues" \
  -d repository=octo-org/website -d state=open
```

```json
{
  "items": [
    {
      "id": "2001",
      "repository": "octo-org/website",
      "number": 42,
      "title": "Checkout fails on mobile",
      "state": "open",
      "author": "octocat",
      "assignees": ["hubot"],
      "labels": ["bug"],
      "url": "https://github.com/octo-org/website/issues/42"
    }
  ],
  "next_cursor": null
}
```

The real answer has more fields. `/docs` lists them all.

## What is stored

`github.repository`, `github.issue`, `github.pull_request`, `github.comment` and `github.release`.

| Case | What happens |
| --- | --- |
| Pull requests | GitHub lists them as issues too. Here each is stored once, as a pull request. |
| State | An issue is `open` or `closed`. A pull request is `open`, `closed` or `merged`. |
| Comments | Comments on issues and pull requests, and review comments on lines of code. `kind` tells them apart. |
| Text | Descriptions, comments and release notes are stored in Markdown, as they were written. |
| Logins | Stored in lower case, because GitHub does not tell them apart by case. |
| Issue turned into a pull request | It leaves the issues, and is stored as a pull request. |
| Moved issue | An issue that is transferred gets a new id and number on GitHub. The old one is removed. The new one is stored when its repository is synced. |
| Deleted | Deleted issues, comments and releases are removed within a day. |
| Turned off | When a repository turns off issues or pull requests, the stored ones are removed. |
| Draft release | Stored when the owner of the token may push to the repository, because GitHub shows it only to them. |
| Left out | The summary text of a review, commits, files, reactions, projects and discussions are not stored. |

## Sync

A sync runs every 15 minutes and reads what changed. It asks GitHub whether each list is still the same. A list that did not change does not count toward the rate limit.

GitHub does not report what was deleted. So once a day, issues, comments and releases are read in full, after the changes. That takes one call for each 100, and one for each record that is gone. An edit of an older release, past the latest 100, is found then too. GitHub does not count it as a change when a label or a person gets another name. Issues get the new name in the daily read. A pull request gets it when it changes, or in a full resync.

A repository that changes its name keeps its records, and all of them are read again. When a repository cannot be read any more, a warning names it, and what was stored stays. Remove it from the form to remove its records.

To start a sync by hand, send `github.repository` as the `resource`. It reads everything above, not only the repositories:

```sh
curl -X POST -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  "$PUBLIC_URL/api/integrations/$INTEGRATION_ID/sync" \
  -d '{"resource": "github.repository", "mode": "incremental"}'
```

This call needs a key with `manage`.

## Read

An API key with `read` can use these paths under `/github-integration/{id}`:

| Path | Filters |
| --- | --- |
| `/issues` | `repository`, `state`, `type`, `label`, `author`, `assignee`, `milestone`, `updated_after`, `updated_before`, `q`, `sort` |
| `/pull-requests` | The same without `type`, and `reviewer` |
| `/comments` | `repository`, `number`, `author`, `updated_after`, `updated_before`, `q`, `sort` |
| `/releases` | `repository`, `tag`, `q`, `sort` |
| `/repositories` | `q` |
| `/threads/{owner}/{name}/{number}` | One issue or pull request with its comments. `live=true` asks GitHub. |

Each list pages with `limit` and `cursor`. Add an id to read one record. An unknown parameter or repository is refused, so that mistake does not look like an empty result.

The agent guide at `/docs/agents.md` has workflows for a customer's message, a released fix, and what changed in a repository.

## Limits and errors

A token may send 5,000 calls an hour, together with everything else that its owner uses on GitHub ([rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api), checked 31 December 2026). The first load takes about one call for each 100 records. A very large repository can take several hours: the load waits when the limit is used up, and goes on from there.

| What happened | API call | Sync |
| --- | --- | --- |
| GitHub limits the calls | 429 `rate_limited` with `Retry-After` | Waits as long as GitHub asks, or a minute |
| GitHub does not answer after 3 more tries | 503 `service_unavailable` | Tried again later |
| The token was revoked or expired | 409 `integration_disconnected` | Tried again, then the integration shows the error |
| A permission is missing | 403 `provider_scope_missing` | A warning names the lists and the repository. The rest is synced. |

Deleting the integration does not end the token. Delete it on GitHub too.
