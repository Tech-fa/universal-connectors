# Who may do what

Universal Connectors has one kind of account: an admin. Every user row is stored as an admin. There is no second role. See [`backend/app/auth/service.py`](../../backend/app/auth/service.py) and [`backend/app/auth/models.py`](../../backend/app/auth/models.py).

## First admin

If no user exists yet, the install needs a first admin.

- If `ADMIN_EMAIL` and `ADMIN_PASSWORD` are both set, the process creates that admin when it starts. See `bootstrap_admin` in [`backend/app/auth/service.py`](../../backend/app/auth/service.py).
- If those settings are empty, the Vue app sends the visitor to the setup screen. Anyone who can open the app can create the first admin there. See [`frontend/src/views/SetupView.vue`](../../frontend/src/views/SetupView.vue) and `POST /api/auth/setup` in [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).
- Setup locks the users table so two people cannot both become the first admin. A second setup call is refused. See `lock_first_admin` in [`backend/app/auth/service.py`](../../backend/app/auth/service.py).
- After a user exists, `ADMIN_EMAIL` and `ADMIN_PASSWORD` do nothing. They do not reset the password.

Email is stored in lowercase with surrounding spaces removed. The password is stored as an Argon2 hash, never as the typed password. See [`backend/app/auth/passwords.py`](../../backend/app/auth/passwords.py). The API only requires that email and password are not empty. See [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).

## Sign-in

A person signs in with email and password on the sign-in screen. See [`frontend/src/views/SignInView.vue`](../../frontend/src/views/SignInView.vue).

A successful sign-in sets a cookie named `uc_session`. The cookie is marked HttpOnly and SameSite=Lax. It is marked Secure only when `PUBLIC_URL` starts with `https`. See [`backend/app/auth/service.py`](../../backend/app/auth/service.py).

The session stays valid until the person signs out. The session row has no expiry time. See [`backend/app/auth/models.py`](../../backend/app/auth/models.py).

Five failed sign-ins for the same email and the same client address within 15 minutes block further tries for that pair. The count lives in process memory, so a restart clears it. See [`backend/app/auth/rate_limit.py`](../../backend/app/auth/rate_limit.py).

Sign-out needs a signed-in session and the CSRF header. See `POST /api/auth/sign-out` in [`backend/app/auth/routes.py`](../../backend/app/auth/routes.py).

## What is public

These API calls work without a session. See [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py):

- `GET /api/health` — status, version, whether the database answers, and whether the job worker thread is alive. See [`backend/app/main.py`](../../backend/app/main.py).
- `GET /api/auth/session` — whether setup is still needed and whether this browser is signed in.
- `POST /api/auth/sign-in`
- `POST /api/auth/setup` — only while no user exists.

API docs at `/docs`, `/redoc`, and `/openapi.json` are outside `/api`, so they open without a session. See [`backend/app/main.py`](../../backend/app/main.py).

The server also returns the Vue page without checking the cookie. The Vue router then sends a visitor who is not signed in to setup or sign-in. See [`frontend/src/router/index.ts`](../../frontend/src/router/index.ts).

## What needs a signed-in session

Every other `/api` call needs the `uc_session` cookie. A missing or unknown cookie gets "Not authenticated". See [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py).

Writes (`POST`, `PUT`, `PATCH`, `DELETE`) also need the `X-CSRF-Token` header to match the session. A missing or wrong token is refused.

A signed-in admin may:

- See the home screen and sign out. See [`frontend/src/views/HomeView.vue`](../../frontend/src/views/HomeView.vue).
- List connectors and open one connector's form schema. See `GET /api/connectors` in [`backend/app/main.py`](../../backend/app/main.py).
- Save an integration and run its connection test. See [Integrations](integrations.md).
- Create, list, open, rotate, and revoke their own API keys. See [API keys](api-keys.md).

An API key cannot call the API. The middleware accepts only the session cookie. See [`backend/app/auth/middleware.py`](../../backend/app/auth/middleware.py).

Connector paths `/{slug}-integration/` currently answer "Not Found" for every method. See [`backend/app/main.py`](../../backend/app/main.py).
