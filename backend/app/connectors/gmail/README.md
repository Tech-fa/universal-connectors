# Gmail connector

Connect one Gmail account to this install. Only the Google OAuth client ID and client secret are needed to start. After you approve access at Google, the integration stores the connected address. One integration holds one Gmail account. Reconnecting a different address is refused.

While the Google OAuth consent screen is in **Testing**, Google ends refresh tokens after **7 days**. Publish the app, or reconnect when the integration becomes disconnected.

## Setup in Google Cloud Console

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Open **APIs & Services → Library**, search for **Gmail API**, and enable it.
3. Open **APIs & Services → OAuth consent screen**. Choose External (or Internal for a Workspace). Add your Google account as a test user while the app is in Testing. Add the scopes that match the access you will choose:
   - Read only: `gmail.readonly`
   - Read and write: `gmail.modify` and `gmail.send`
4. Open **APIs & Services → Credentials → Create credentials → OAuth client ID**. Choose **Web application**.
5. Under **Authorized redirect URIs**, paste the redirect URL shown on the Gmail form. It is this install's `PUBLIC_URL` plus `/api/oauth/callback`.
6. Create the client. Copy the **client ID** and **client secret**.

## Save and connect

1. Create a Gmail integration. Fill in the client ID and client secret. Other fields are optional:
   - **Name** — a label in this install.
   - **Access** — read only (default) or read and write.
   - **Labels to sync** — leave empty to sync every label except SPAM and TRASH.
   - **Backfill** — since a date, the last N messages, or the last 30 days (default).
   - **Polling interval** — minutes between checks. Default 1.
   - **Pub/Sub** (optional) — Google Cloud project ID, topic `projects/<project>/topics/<topic>`, pull subscription, and a service-account JSON file.
2. Submit the form. The integration waits in `connecting`.
3. Start connect (`POST /api/integrations/{id}/connect`) and open the authorization URL.
4. Sign in with the Gmail account and approve every requested permission. If a permission is left unticked, the integration goes to `error` and names the missing scope.
5. Google asks for offline access and always shows the consent screen, so a refresh token is issued.
6. After a successful callback the browser shows **Connected** and the integration is `active`. Read the connected address with `GET /gmail-integration/{id}/account` (API key). The same address is kept if you reconnect the same account. Reconnecting a different address is refused: the browser shows **Could not connect**, `last_error` names both addresses, and the first account stays connected.

## Optional Pub/Sub

Pub/Sub is not required to connect. If you fill it in later:

1. In the same Google Cloud project, open **Pub/Sub → Topics** and create a topic.
2. Create a **pull** subscription on that topic.
3. Create a service account, grant it Pub/Sub subscribe rights, and download the JSON key.
4. Save the project ID, topic, subscription, and JSON file on the form.

This connector does not check Pub/Sub yet.
