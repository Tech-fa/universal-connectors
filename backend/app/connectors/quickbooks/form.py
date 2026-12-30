"""QuickBooks connector form: the Intuit app and the company to read."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.kit import ui_field

PORTAL = "the Intuit Developer portal"

HELP_CLIENT_ID = (
    f"Open your app in {PORTAL}, choose Keys & OAuth, and copy the Client ID. Use the Production keys for a real"
    " company and the Development keys for a sandbox company. In the app's"
    " Settings → Redirect URIs, add the redirect address shown at the bottom of this form. For a real company it must"
    " start with https and may not be an IP address."
)
HELP_CLIENT_SECRET = "The Client secret from the same page and the same set of keys. Keep it private."
HELP_ENVIRONMENT = "Production is a real company. Sandbox is a test company from Intuit, and needs the Development keys."
HELP_COMPANY_ID = (
    "In QuickBooks Online, open Settings → Account and settings → Billing & subscription, and copy the Company ID."
    " For a sandbox company, copy it from the list of sandboxes in the Intuit Developer portal. When you connect,"
    " choose this same company. Spaces are fine."
)


class QuickBooksForm(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "x-ui": {
                "steps": [
                    {"id": "app", "title": "Intuit app"},
                    {"id": "company", "title": "Company"},
                ]
            }
        }
    )

    client_id: str = ui_field(
        label="Intuit client ID", help=HELP_CLIENT_ID, field_type="text", required=True, step="app"
    )
    client_secret: str = ui_field(
        label="Intuit client secret",
        help=HELP_CLIENT_SECRET,
        field_type="secret",
        required=True,
        secret=True,
        step="app",
    )
    environment: str = ui_field(
        label="Environment",
        help=HELP_ENVIRONMENT,
        field_type="select",
        required=False,
        default="production",
        options=["production", "sandbox"],
        step="company",
    )
    company_id: str = ui_field(
        label="Company ID",
        help=HELP_COMPANY_ID,
        field_type="text",
        required=True,
        pattern=r"^ *[0-9]([ -]*[0-9]){4,24} *$",
        step="company",
    )
