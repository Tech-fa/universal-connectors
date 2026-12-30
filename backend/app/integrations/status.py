"""Integration status changes, history, and pause or resume."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from app.db import get_session_factory
from app.errors import ApiError
from app.integrations.models import Integration, IntegrationStatusHistory

STATUSES = ("draft", "connecting", "active", "paused", "error", "disconnected", "deleting")

# None is a new integration that has not been given a status yet.
ALLOWED_MOVES: dict[str | None, frozenset[str]] = {
    None: frozenset({"draft", "connecting", "active", "error"}),
    "draft": frozenset({"draft", "connecting", "active", "error", "deleting"}),
    "connecting": frozenset({"connecting", "active", "error", "disconnected", "draft", "deleting"}),
    "active": frozenset({"active", "paused", "error", "disconnected", "draft", "deleting"}),
    "paused": frozenset({"paused", "active", "deleting"}),
    "error": frozenset({"error", "active", "paused", "disconnected", "draft", "connecting", "deleting"}),
    "disconnected": frozenset({"disconnected", "connecting", "active", "deleting"}),
    "deleting": frozenset({"deleting"}),
}

PAUSE_FROM = frozenset({"active", "error"})


def set_status(
    integration_id: uuid.UUID,
    new_status: str,
    *,
    reason: str,
    fix_hint: str | None = None,
) -> Integration:
    """Change an integration status and record the move.

    A move that is not allowed raises ``conflict`` and writes no history row.
    The same status again is left as it is, with no extra history row.
    """

    if new_status not in STATUSES:
        raise ApiError(
            "invalid_request",
            f"The status {new_status} is not valid.",
            hint="Use draft, connecting, active, paused, error, disconnected or deleting.",
        )
    if not reason.strip():
        raise ApiError("invalid_request", "A status change needs a reason.", hint="Send a reason.")

    # Imported here, because the alerts read the integration models of this package.
    from app.alerts.incidents import note_reason, note_status

    now = datetime.now(timezone.utc)
    with get_session_factory().begin() as session:
        # Locked, so two changes at the same time cannot both start from the old status. The weaker lock
        # does not wait for rows that are being added to the integration.
        integration = session.get(Integration, integration_id, with_for_update={"key_share": True})
        if integration is None:
            raise ApiError("integration_not_found")
        old_status = integration.status or None
        if old_status == "":
            old_status = None
        if old_status == new_status:
            note_reason(session, integration.id, new_status, reason=reason, fix_hint=fix_hint)
            session.refresh(integration)
            session.expunge(integration)
            return integration
        allowed = ALLOWED_MOVES.get(old_status, frozenset())
        if new_status not in allowed:
            raise ApiError(
                "conflict",
                f"The integration cannot move from {old_status} to {new_status}.",
                hint="Read the current status, then choose a move that status allows.",
            )
        integration.status = new_status
        if new_status == "error":
            integration.last_error = reason
        elif new_status in {"active", "draft", "connecting"}:
            integration.last_error = None
        session.add(
            IntegrationStatusHistory(
                id=uuid.uuid4(),
                integration_id=integration.id,
                old_status=old_status,
                new_status=new_status,
                reason=reason,
                fix_hint=fix_hint,
                changed_at=now,
            )
        )
        note_status(session, integration.id, new_status, reason=reason, fix_hint=fix_hint, now=now)
        session.flush()
        session.refresh(integration)
        session.expunge(integration)
        return integration


def pause_integration(integration_id: uuid.UUID) -> Integration:
    integration = _load(integration_id)
    if integration.status not in PAUSE_FROM:
        raise ApiError(
            "conflict",
            "Only an active or error integration can be paused.",
            hint="Finish or resume the integration, then pause it.",
        )
    paused = set_status(
        integration_id,
        "paused",
        reason="Paused by a user.",
        fix_hint="Resume the integration to use it again.",
    )
    _call_connector_hook(paused, "on_pause")
    return paused



def resume_integration(integration_id: uuid.UUID) -> Integration:
    integration = _load(integration_id)
    if integration.status != "paused":
        raise ApiError(
            "conflict",
            "Only a paused integration can be resumed.",
            hint="Pause the integration first, then resume it.",
        )
    resumed = set_status(
        integration_id,
        "active",
        reason="Resumed by a user.",
        fix_hint="Call the integration endpoints again.",
    )
    _call_connector_hook(resumed, "on_resume")
    return resumed


def _call_connector_hook(integration: Integration, name: str) -> None:
    from app.connectors.registry import get_enabled
    from app.kit.context import set_vault_integration

    connector = get_enabled(integration.connector_slug)
    hook = None if connector is None else getattr(connector, name, None)
    if not callable(hook):
        return
    set_vault_integration(integration.id)
    try:
        hook()
    finally:
        set_vault_integration(None)



def apply_submit_status(
    integration_id: uuid.UUID,
    *,
    test_result: dict[str, Any] | None,
    connecting: bool,
) -> Integration:
    """Set the status that follows a submitted form."""

    if connecting:
        return set_status(
            integration_id,
            "connecting",
            reason="Waiting for the user to connect the account.",
            fix_hint="Complete the provider consent, then save the integration again.",
        )
    if test_result is not None and test_result.get("ok") is True:
        return set_status(
            integration_id,
            "active",
            reason="The connection test passed.",
            fix_hint="Use the integration.",
        )
    problems = []
    if isinstance(test_result, dict):
        raw = test_result.get("problems")
        if isinstance(raw, list):
            problems = [item for item in raw if isinstance(item, dict)]
    reason = "The connection test failed."
    hint = "Correct the saved settings and run the test again."
    if problems:
        first = problems[0]
        message = first.get("message")
        problem_hint = first.get("hint")
        if isinstance(message, str) and message:
            reason = message
        if isinstance(problem_hint, str) and problem_hint:
            hint = problem_hint
    return set_status(integration_id, "error", reason=reason, fix_hint=hint)


def _load(integration_id: uuid.UUID) -> Integration:
    with get_session_factory()() as session:
        integration = session.get(Integration, integration_id)
        if integration is None:
            raise ApiError("integration_not_found")
        session.expunge(integration)
        return integration
