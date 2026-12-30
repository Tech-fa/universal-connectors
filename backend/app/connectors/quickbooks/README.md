# QuickBooks Online connector

Connect one QuickBooks Online company to this install and read its invoices, payments, bills, customers, vendors, items, and accounts. One integration holds one company. For a second company, create a second integration.

This connector only reads. Intuit has one accounting permission, and it also allows changes, so the consent page says so. The connector's client can send nothing but `GET` requests to QuickBooks, and a test checks that. It does not create invoices, take payments, or read payroll, and it does not work with QuickBooks Desktop.

## Before you start

You need an Intuit account, and to connect a real company you must be an admin of it. To try the connector without real books, use a **sandbox** company: a new Intuit developer account comes with one.

Intuit accepts these redirect addresses:

| Company | Keys | Redirect address |
| --- | --- | --- |
| Sandbox | Development | `http://localhost…` is fine. |
| Real (production) | Production | It must start with `https://` and use a domain name, not an IP address. |

So to connect a real company, set `PUBLIC_URL` to an `https` address with a domain name first.

## Setup at Intuit

1. Sign in to the [Intuit Developer portal](https://developer.intuit.com/) and open **My Hub → App dashboard**.
2. Create an app for QuickBooks Online with the **Accounting** permission (`com.intuit.quickbooks.accounting`). Nothing else is needed.
3. Open **Keys & OAuth** for the keys you will use: **Development** for a sandbox company, **Production** for a real one. Intuit asks some questions about the app before it shows the production keys.
4. Copy the **Client ID** and the **Client secret**.
5. Open **Settings → Redirect URIs**, choose the tab of the same keys, and add the redirect address shown at the bottom of the form. It is this install's `PUBLIC_URL` plus `/api/oauth/callback`, and it must match exactly.
6. Find the **Company ID**:
   - Real company: in QuickBooks Online, open **Settings → Account and settings → Billing & subscription**.
   - Sandbox company: in the developer portal, open the list of sandboxes.

## Save and connect

1. Create a QuickBooks Online integration and fill in the form:
   - **Name** — a label in this install. Optional.
   - **Intuit client ID** and **Intuit client secret** — from step 4.
   - **Environment** — production (default) or sandbox. It must match the keys.
   - **Company ID** — from step 6. Spaces are fine.
2. Submit the form. The integration waits in `connecting`.
3. Start connect (`POST /api/integrations/{id}/connect`) and open the authorization URL.
4. Sign in, **choose the company whose ID you entered**, and approve.
5. The browser shows **Connected** and the integration is `active`. The first load starts.

The connection test reads the company with this ID. If QuickBooks refuses, the error is on the **Company ID** field: the ID is wrong, it belongs to another company than the one you chose, or the environment does not match the keys. Correct the form to test again, or connect again to choose the other company. The first load then starts within 5 minutes.

After that the integration keeps to this company. If the form is changed to another one, the test and the sync refuse it, so the records of two companies are never mixed.

## First call

Create an API key with `read`, then list the overdue invoices:

```sh
curl -H "Authorization: Bearer $API_KEY" \
  "$PUBLIC_URL/quickbooks-integration/$INTEGRATION_ID/invoices?status=overdue&sort=dueDate"
```

```json
{
  "items": [
    {
      "id": "130",
      "number": "1037",
      "status": "open",
      "dueDate": "2026-01-04",
      "customerId": "24",
      "customerName": "Sonnenschein Family Store",
      "total": 362.07,
      "balance": 362.07,
      "currency": "USD"
    }
  ],
  "next_cursor": null
}
```

The real answer has more fields. `/docs` lists them all.

## What is stored

`quickbooks.invoice`, `quickbooks.payment`, `quickbooks.bill`, `quickbooks.customer`, `quickbooks.vendor`, `quickbooks.item` and `quickbooks.account`. The stored id is the QuickBooks id.

| Case | What happens |
| --- | --- |
| Invoice and bill status | `open` when something is still owed, `paid` when nothing is, or `voided`. A partly paid one is `open`. |
| Overdue | It is not stored, because it changes with the day. The filter `status=overdue` finds open ones due before today, in UTC. |
| Voided | QuickBooks has no field for it. It sets the amounts to 0 and puts "Voided" before the private note. A voided record stays, and is marked. |
| Deleted | The record is soft-deleted, so an app that follows `changed_since` sees it. |
| Inactive | QuickBooks does not delete customers, vendors, items and accounts. It makes them inactive. They stay, with `active` false. |
| Currency | Amounts are in `currency`. It is empty when QuickBooks names none; the amounts are then in the company's home currency. Do not add up amounts in different currencies. |
| Left out | Tax ids, bank details, postal addresses, and the private notes of invoices and payments are not stored. |

## Sync

After the account is connected, a backfill job reads everything. After that, a sync runs every 15 minutes and asks QuickBooks only for what changed, in one call. You can start one with `POST /api/integrations/{id}/sync` and `{ "resource": "quickbooks.invoice", "mode": "incremental" }`. It syncs every kind of record, not only invoices.

A kind of record is read in full again when:

- the last sync was more than 29 days ago, because QuickBooks keeps changes for 30 days;
- 1,000 or more of that kind changed, because QuickBooks puts at most 1,000 in one answer and does not say when it left some out;
- it is a customer, vendor, item or account, and a day has passed. QuickBooks does not promise to report a customer as changed when only the balance moved. So a stored balance or stock count can be up to a day old. The balance of an invoice or bill does not wait for this.

Before a full read removes a stored record that it did not see, it asks QuickBooks for that record by id.

## Read

An API key with `read` can use these paths under `/quickbooks-integration/{id}`:

| Path | Filters |
| --- | --- |
| `/company` | |
| `/invoices` | `customer`, `status`, `due_from`, `due_to`, `min_balance`, `max_balance`, `date_from`, `date_to`, `updated_since`, `q`, `sort` |
| `/bills` | the same, with `vendor` in place of `customer` |
| `/payments` | `customer`, `date_from`, `date_to`, `unapplied`, `voided`, `updated_since`, `q` |
| `/customers`, `/vendors` | `active`, `min_balance`, `max_balance`, `updated_since`, `q` |
| `/items` | `type`, `sku`, `active`, `updated_since`, `q` |
| `/accounts` | `type`, `classification`, `active`, `updated_since`, `q` |

Each list pages with `limit` and `cursor`. Add an id to read one record, such as `/invoices/130`; `?live=true` reads it from QuickBooks. `customer` and `vendor` take an id or the exact name. Days are `YYYY-MM-DD` and both ends are included. An unknown parameter is refused, so a misspelt filter never returns everything.

The agent guide at `/docs/agents.md` has workflows for overdue invoices, what one customer owes, and the bills to pay.

## Limits and errors

QuickBooks allows 500 calls a minute for each company, and 10 a second for each app and company. An app on Intuit's free tier gets [500,000 read calls a month](https://developer.intuit.com/app/developer/qbo/docs/get-started/partner-faq) for all its companies together (checked 30 December 2026). A sync without changes is one call, so one company needs about 3,000 a month, plus the daily reads.

| What happened | API call | Sync |
| --- | --- | --- |
| QuickBooks limits the calls | 429 `rate_limited` with `Retry-After` | Waits as long as QuickBooks asks, or a minute |
| QuickBooks does not answer after 3 more tries | 503 `service_unavailable` | Tried again later |
| Access was revoked or ended | 409 `integration_disconnected` | Stops until you connect again |
| The company refuses this account | 403 `provider_scope_missing` | Tried again, then the integration shows the error |

Intuit replaces the refresh token about once a day. The new one is saved and the old one is not used again. Access ends when it is not used for 100 days, and after 5 years at most. Then connect again.

When you delete the integration, its access is ended at Intuit too.
