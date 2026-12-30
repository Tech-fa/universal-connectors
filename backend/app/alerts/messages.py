"""The text of an alert, and the JSON that chat tools take."""

from __future__ import annotations

import re
from typing import Any

from app.alerts.models import AlertIncident
from app.integrations.models import Integration
from app.outbound import host_of, parse_url
from app.settings import get_settings

MAX_PART = 500  # Discord refuses a message of more than 2000 characters
SLACK_HOSTS = frozenset({"hooks.slack.com", "hooks.slack-gov.com"})
DISCORD_DOMAINS = ("discord.com", "discordapp.com")

TEST_MESSAGE = "This is a test alert from Universal Connectors. Alerts about integrations will arrive here."


# What could notify people: @channel, <!channel>, <users/all>. An email address is left as it is.
MENTION = re.compile(r"(?<!\w)@|<")
ZERO_WIDTH_SPACE = "\u200b"


def broken_message(integration: Integration, connector_name: str, incident: AlertIncident) -> str:
    lines = [
        f"{_part(integration.name)} ({_part(connector_name)}) is not working.",
        f"Status: {incident.status}",
        f"Reason: {_part(incident.reason)}",
    ]
    if incident.fix_hint:
        lines.append(f"What to do: {_part(incident.fix_hint)}")
    lines.append(_link(integration))
    return "\n".join(lines)


def recovered_message(integration: Integration, connector_name: str) -> str:
    return f"{_part(integration.name)} ({_part(connector_name)}) works again.\nStatus: active\n{_link(integration)}"


def message_body(url: str, text: str) -> dict[str, Any]:
    """Return the JSON for the receiver. Slack, Mattermost and Google Chat read ``text``."""

    parsed = parse_url(url)
    host = host_of(parsed)
    slack_style = parsed.path.endswith("/slack")  # Discord takes the Slack format there
    if not slack_style and any(host == domain or host.endswith(f".{domain}") for domain in DISCORD_DOMAINS):
        return {"content": text, "allowed_mentions": {"parse": []}}
    if host in SLACK_HOSTS:
        # Slack reads <!channel> as a mention, and asks for these three characters to be escaped.
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return {"text": text}


def _link(integration: Integration) -> str:
    return f"{get_settings().PUBLIC_URL.rstrip('/')}/integrations/{integration.id}"


def _part(value: str) -> str:
    """One line that notifies nobody, and that is not longer than a chat message can hold."""

    line = " ".join(value.split())
    if len(line) > MAX_PART:
        line = f"{line[: MAX_PART - 1]}…"
    return MENTION.sub(rf"\g<0>{ZERO_WIDTH_SPACE}", line)
