"""Connection-test types and the core runner used after save and on demand."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from copy import deepcopy
from typing import Any, TypedDict

from pydantic import BaseModel, ConfigDict, Field

from app.connectors.registry import LoadedConnector, get_enabled

logger = logging.getLogger(__name__)


class ConnectionProblemDict(TypedDict):
    field: str
    message: str
    hint: str


class ConnectionTestOk(TypedDict):
    ok: bool


class ConnectionTestFailed(TypedDict):
    ok: bool
    problems: list[ConnectionProblemDict]


ConnectionTestResultDict = ConnectionTestOk | ConnectionTestFailed


class ConnectionProblem(BaseModel):
    field: str = Field(
        "",
        description="The settings field that causes the problem. Empty when it is not about one field.",
        examples=["api_token"],
    )
    message: str = Field(description="What went wrong.", examples=["The provider rejected the token."])
    hint: str = Field(description="What to do next.", examples=["Create a new token and save it."])


class ConnectionTestResult(BaseModel):
    model_config = ConfigDict(extra="allow", json_schema_extra={"examples": [{"ok": True}]})

    ok: bool = Field(description="True when the provider accepted the settings.", examples=[True])
    problems: list[ConnectionProblem] = Field(
        default_factory=list, description="What to correct. Left out when `ok` is true."
    )

    def as_dict(self) -> dict[str, Any]:
        payload = self.model_dump(exclude_none=True)
        if self.ok:
            payload.pop("problems", None)
            return payload
        return {
            "ok": False,
            "problems": [problem.model_dump() for problem in self.problems],
        }


def form_field_names(connector: LoadedConnector) -> set[str]:
    return set(connector.form.model_fields)


def normalize_connection_result(
    raw: Any,
    allowed_fields: set[str],
) -> ConnectionTestResult:
    """Coerce a connector return value into the public result shape."""

    if isinstance(raw, ConnectionTestResult):
        payload: Mapping[str, Any] = raw.as_dict() if raw.ok else raw.model_dump()
    elif isinstance(raw, Mapping):
        payload = raw
    else:
        return _failed(
            field="",
            message="The connector connection test returned an invalid result.",
            hint="Return {ok: true} or {ok: false, problems: [{field, message, hint}]}.",
        )

    if payload.get("ok") is True:
        extra = {
            key: value
            for key, value in payload.items()
            if key not in {"ok", "problems"} and _safe_success_value(key, value)
        }
        return ConnectionTestResult(ok=True, **extra)

    problems = _normalize_problems(payload.get("problems"), allowed_fields)
    if not problems:
        problems = [
            ConnectionProblem(
                field="",
                message="The connection test failed.",
                hint="Check the saved settings and try the connection test again.",
            )
        ]
    return ConnectionTestResult(ok=False, problems=problems)


def run_connection_test(connector_slug: str, settings: Mapping[str, Any]) -> dict[str, Any]:
    """Run the connector connection test and return the public result shape."""

    connector = get_enabled(connector_slug)
    if connector is None:
        return _failed(
            field="",
            message=f"Connector {connector_slug} is not available.",
            hint="Enable the connector and save the integration again.",
        ).as_dict()

    try:
        raw = connector.connection_test(deepcopy(dict(settings)))
    except Exception as exc:  # noqa: BLE001 - a connector failure must become a test result
        # The exception text can hold secrets, such as a token in a URL, so only its type is shown.
        error = type(exc).__name__
        logger.warning("Connection test of connector %s raised %s", connector_slug, error)
        return _failed(
            field="",
            message=f"The connection test stopped with an error ({error}).",
            hint="Check the saved settings and the provider, then run the test again.",
        ).as_dict()

    return normalize_connection_result(raw, form_field_names(connector)).as_dict()


def _normalize_problems(raw_problems: Any, allowed_fields: set[str]) -> list[ConnectionProblem]:
    if not isinstance(raw_problems, list):
        return []

    problems: list[ConnectionProblem] = []
    for item in raw_problems:
        if not isinstance(item, Mapping):
            continue
        field = item.get("field", "")
        if not isinstance(field, str):
            field = ""
        if field and field not in allowed_fields:
            field = ""
        message = item.get("message")
        hint = item.get("hint")
        problems.append(
            ConnectionProblem(
                field=field,
                message=message if isinstance(message, str) and message else "The connection test reported a problem.",
                hint=hint if isinstance(hint, str) and hint else "Correct the saved settings and run the test again.",
            )
        )
    return problems


def _safe_success_value(key: str, value: Any) -> bool:
    if key in {"email", "address"}:
        return isinstance(value, str)
    if key in {"messages_total", "messagesTotal"}:
        return isinstance(value, int)
    if key == "warnings":
        return isinstance(value, list)
    return False


def _failed(*, field: str, message: str, hint: str) -> ConnectionTestResult:
    return ConnectionTestResult(
        ok=False,
        problems=[ConnectionProblem(field=field, message=message, hint=hint)],
    )
