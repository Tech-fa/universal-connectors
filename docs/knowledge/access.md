# Who may do what

Universal Connectors has one kind of account: an admin. Every user row is stored as an admin. There is no second role, so everyone who has an account may do everything, including inviting and removing people. See [`backend/app/auth/service.py`](../../backend/app/auth/service.py) and [`backend/app/auth/models.py`](../../backend/app/auth/models.py).

## First admin

If no user exists yet, the install needs a first admin.

- If `ADMIN_EMAIL` and `ADMIN_PASSWORD` are both set, the process creates that admin when it starts. See `bootstrap_admin` in [`backend/app/auth/service.py`](../../backend/app/auth/service.py).
- If those settings are empty, the Vue app sends the visitor to the setup screen. Anyone who can open the app can create the first admin there. See [`frontend/src/pages/SetupPage.vue`](../../frontend/src/pages/SetupPage.vue) and `POST /api/auth/setup` in [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).
- Setup locks the users table so two people cannot both become the first admin. A second setup call is refused. See `lock_people` in [`backend/app/auth/service.py`](../../backend/app/auth/service.py).
- After a user exists, `ADMIN_EMAIL` and `ADMIN_PASSWORD` do nothing. They do not reset the password. A person who is locked out uses [`connectors reset-password`](#a-lost-password).

Email is stored in lowercase with surrounding spaces removed. The password is stored as an Argon2 hash, never as the typed password. See [`backend/app/auth/passwords.py`](../../backend/app/auth/passwords.py). The API only requires that email and password are not empty. See [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).

## Sign-in

A person signs in with email and password on the sign-in screen. See [`frontend/src/pages/SignInPage.vue`](../../frontend/src/pages/SignInPage.vue).

A successful sign-in sets a cookie named `uc_session`. The cookie is marked HttpOnly and SameSite=Lax. It is marked Secure only when `PUBLIC_URL` starts with `https`. See [`backend/app/auth/service.py`](../../backend/app/auth/service.py).

A session ends 7 days after the sign-in. Using the app does not make it longer. After that the person signs in again. It ends earlier when the person signs out, changes the password in another browser, or is removed. The session row holds the time, and the cookie gets the same life. Old rows are deleted at the next sign-in of anyone. See `SESSION_LIFETIME` in [`backend/app/auth/service.py`](../../backend/app/auth/service.py).

Sessions from before this rule got 7 days from the upgrade.

Five failed sign-ins for the same email and the same client address within 15 minutes block further tries for that pair. The count lives in process memory, so a restart clears it. See [`backend/app/auth/rate_limit.py`](../../backend/app/auth/rate_limit.py).

Sign-out needs a signed-in session and the CSRF header. See `POST /api/auth/sign-out` in [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).

## Adding a person

An admin enters an email on the People screen, `/people`, and gets a link. The app has no mail service, so the admin copies the link and sends it. See [`frontend/src/pages/PeoplePage.vue`](../../frontend/src/pages/PeoplePage.vue) and [`backend/app/people/`](../../backend/app/people/).

- The link is `PUBLIC_URL/invite#` and a token. A browser does not send the part after `#`, so the token is in no server or proxy log. The app keeps only a hash of it, and shows the link once.
- It works once, for 7 days. The person sees which email it is for, chooses a password, and is signed in. The account exists from then on.
- A link that was used, cancelled, changed, or that has expired is refused with `invalid_invite`. The answer does not say which.
- Inviting the same email again makes a new link, and the older one stops. An email that has an account cannot be invited.
- Whoever opens the link first gets the account. The app does not check that they own the email.

The People screen lists the invites that were not used, also the expired ones, until an admin cancels them.

## Removing a person

An admin can remove anyone, including themselves. The last admin cannot be removed (`last_admin`). Two admins who remove each other at the same moment do not leave an empty install: the second call is refused. See `remove_person` in [`backend/app/people/service.py`](../../backend/app/people/service.py).

Removal cannot be undone. It takes effect at once:

- **The API keys that the person made stop working.** The person may have a copy of them. The screen says how many keys are in use before the admin confirms, and `GET /api/people` has the number as `active_api_keys`. A program that uses such a key is refused with `invalid_api_key` and needs a new key from someone else. Keys cannot be handed over to another person.
- All sessions of the person end.
- Invites that the person made and that were not used are cancelled.
- An account connection at a provider that the person started and did not finish is refused.

Integrations, stored records and the call log stay. They belong to the install, not to a person.

## Changing a password

A signed-in person changes their password on `/account`, which opens from their email at the top. The current password is needed. Wrong ones count as failed sign-ins, so five within 15 minutes block further tries. The person stays signed in there, and all their other sessions end. Their API keys and the invites they made keep working. See `POST /api/auth/password` in [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).

## A lost password

The app cannot send a reset link. Another admin can remove the person and invite them again, but that stops their API keys. To keep the account, run this where the app runs:

```bash
connectors reset-password admin@example.com
# with Docker Compose
docker compose exec app connectors reset-password admin@example.com
```

It asks for the new password twice and does not show it. When input is piped in, it reads one line instead. It ends all sessions of the person. API keys keep working. For an email that has no account, it lists the emails that have one. A person who is blocked after five failed sign-ins still waits 15 minutes, or restarts the app. See [`backend/app/cli.py`](../../backend/app/cli.py).

## What is public

These API calls work without a session or an API key. See [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py):

- `GET /api/health` — status, version, whether the database answers, and whether the job worker thread is alive. See [`backend/app/main.py`](../../backend/app/main.py).
- `GET /api/auth/session` — whether setup is still needed and whether this browser is signed in.
- `POST /api/auth/sign-in`
- `POST /api/auth/setup` — only while no user exists.
- `POST /api/auth/invite` and `POST /api/auth/accept-invite` — the token of the invite is the proof.
- `GET /api/oauth/callback` — the provider returns the browser here. The signed `state` is the proof. A signed-in session is not required.

API docs at `/docs`, `/redoc`, `/openapi.json`, `/llms.txt`, and `/docs/agents.md` are outside `/api`, so they open without a session. See [API documentation](api-docs.md).

The server also returns the Vue page without checking the cookie. The Vue router then sends a visitor who is not signed in to setup or sign-in. See [`frontend/src/router/index.ts`](../../frontend/src/router/index.ts) and [Web app](web.md).

## What needs a session or an API key

Every other `/api` call, every `/{slug}-integration/` call, and every `/mcp` call needs proof of identity. See [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py).

A caller may send an API key as `Authorization: Bearer` or as `X-API-Key`. `Authorization: Bearer` wins if both are present. A key that was sent decides the request, even when the browser also has a session. API key calls do not need the CSRF header. A missing, unknown, expired, or revoked key is refused with 401. The [error codes](api-responses.md#codes) tell these cases apart. See [`backend/app/auth/api_keys.py`](../../backend/app/auth/api_keys.py) and [`backend/app/auth/errors.py`](../../backend/app/auth/errors.py).

If no key is sent, a `/api` call may use the `uc_session` cookie. A missing or unknown cookie is refused. Writes (`POST`, `PUT`, `PATCH`, `DELETE`) with a session also need the `X-CSRF-Token` header to match the session. A missing or wrong token is refused.

The [MCP endpoint](mcp.md) `/mcp` accepts a key only. Its tools need `read`, and reach to the integration they read.

Connector paths `/{slug}-integration/` accept a key only. A web session does not open them, except the two pages that describe one integration: `GET /{slug}-integration/{id}/openapi.json` and `GET /{slug}-integration/{id}/docs`. A key needs `read` and reach to the integration there, as on its other endpoints. See [API documentation](api-docs.md#the-docs-of-one-integration).

The calls that need a session, and refuse an API key, are listed in `needs_session` in [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py): setup, sign-in, sign-out, reading and accepting an invite, changing a password, and every `/api/keys` and `/api/people` route. So a leaked key cannot make itself an account.

A signed-in admin may do everything on the management API:

- See the dashboard, catalogue, integrations, stored records, API keys and activity log, and sign out. See [Web app](web.md).
- List connectors and open one connector's form schema. See `GET /api/connectors` in [`backend/app/main.py`](../../backend/app/main.py).
- Create, list, read, change, pause, resume, sync, connect, and delete integrations, and run a connection test. See [Integrations](integrations.md).
- Create, list, open, rotate, and revoke their own API keys. See [API keys](api-keys.md).
- See the people, invite a person, cancel an invite, and remove a person.
- Change their own password.
- Read the log of all API calls. See [API call log](call-log.md).

An API key may do only what its scopes allow. A web session is not limited by scopes. Permissions do not include each other: a key with only `manage` cannot read. See [`backend/app/auth/scopes.py`](../../backend/app/auth/scopes.py).

For an API key:

- Listing connectors needs `read`.
- Listing or reading integrations needs `read` and reach to those integrations. A key limited to some ids or to one connector slug sees only those.
- Saving or changing an integration needs `manage`. A key limited to ids cannot create one. A key limited to one connector slug may create an integration for that slug. Changing a saved integration also needs reach to that integration.
- Testing, pausing, resuming, syncing, connecting, or deleting a saved integration needs `manage` and reach to that integration. Listing sync runs, activity, resource types, and stored records on `/api/integrations/{id}/records/` need `read` and reach to that integration.
- API key routes and people routes need a signed-in session. A key that calls them is refused with 403. Setup, sign-in, sign-out, invites and the password change also refuse a key.
- Reading the API call log needs `read` and `integrations: all`.
- Reading the [first-run checklist](web.md#first-run-checklist) needs `read` and `integrations: all`. Dismissing it needs `manage` and `integrations: all`.
- Reading the [alert settings](alerts.md) needs `read` and `integrations: all`. Changing them or sending a test needs `manage` and `integrations: all`.
- Listing [webhooks](webhooks.md) and their deliveries needs `read` and reach to that integration. Creating, turning on or off, or deleting one needs `manage` and reach to that integration.
- Connector paths need `read` for `GET`, `HEAD`, and `OPTIONS`, and `write` for other methods, plus reach to that connector slug. A key limited to ids passes this slug check. After the slug check, the core loads the integration named in the path. An unknown id, a value that is not an integration id, or an id that belongs to another connector, is 404 `integration_not_found`. A key whose scopes do not cover that integration is 403. A draft or connecting integration is 409 `integration_not_ready`. A paused integration is 409 `integration_paused`. A disconnected integration is 409 `integration_disconnected`. An integration being deleted is 409 `integration_deleting`. An integration in `error` stays callable. See [`backend/app/connectors/mount.py`](../../backend/app/connectors/mount.py). The stored-record list and read-one paths under `/{slug}-integration/{id}/records/` use the same checks. See [Stored records](records.md).
