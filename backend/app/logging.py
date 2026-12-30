"""JSON logs on stdout, with request, integration and job ids, and secret redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

REDACTED = "[redacted]"
_KEY_PREFIX_LENGTH = 8
_KEY_SECRET_LENGTH = 32

_FULL_KEY = re.compile(
    rf"ck_[A-Za-z0-9_-]{{{_KEY_PREFIX_LENGTH}}}_[A-Za-z0-9_-]{{{_KEY_SECRET_LENGTH},}}"
)
_HEADER_VALUE = re.compile(
    r"(?i)(['\"]?)(authorization|x-api-key|cookie)\1(\s*[:=]\s*)"
    r"(?:(['\"])(.*?)(?:\4)|(\[redacted\])|([^\r\n,}\]]+))"
)

_context: ContextVar[LogContext | None] = ContextVar("log_context", default=None)
_job_parents: dict[str, tuple[str | None, str | None]] = {}
_job_lock = threading.Lock()


class LogContext:
    """Ids and secret values that belong to one request or one job."""

    def __init__(self) -> None:
        self.request_id: str | None = None
        self.integration_id: str | None = None
        self.job_id: str | None = None
        self.secrets: set[str] = set()


def current_context() -> LogContext:
    context = _context.get()
    if context is None:
        context = LogContext()
        _context.set(context)
    return context


def bind_request(request_id: str) -> LogContext:
    context = LogContext()
    context.request_id = request_id
    _context.set(context)
    return context


def clear_context() -> None:
    _context.set(None)


def set_integration_id(integration_id: str | None) -> None:
    current_context().integration_id = integration_id


def remember_secret(value: object) -> None:
    text = _secret_text(value)
    if text:
        current_context().secrets.add(text)


def remember_header(name: str, value: str) -> None:
    remember_secret(value)
    if name.lower() == "authorization":
        _scheme, _, credentials = value.strip().partition(" ")
        if credentials:
            remember_secret(credentials.strip())


def note_enqueued_job(job_id: str) -> None:
    context = _context.get()
    if context is None:
        return
    with _job_lock:
        _job_parents[job_id] = (context.request_id, context.integration_id)


def bind_job(job_id: str) -> LogContext:
    with _job_lock:
        request_id, integration_id = _job_parents.pop(job_id, (None, None))
    context = LogContext()
    context.job_id = job_id
    context.request_id = request_id
    context.integration_id = integration_id
    _context.set(context)
    return context


def redact_text(text: str, *, headers: bool = True) -> str:
    """Replace known secret values and credential headers with ``[redacted]``.

    Error bodies pass ``headers=False`` so a hint that names Authorization is left
    alone. The header values from this request are already in the secret set.
    """

    context = _context.get()
    secrets = sorted(context.secrets, key=len, reverse=True) if context is not None else []
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, REDACTED)
    if headers:
        text = _HEADER_VALUE.sub(_redact_header, text)
    return _FULL_KEY.sub(REDACTED, text)


def redact_value(value: Any, *, headers: bool = True) -> Any:
    if isinstance(value, str):
        return redact_text(value, headers=headers)
    if isinstance(value, dict):
        return {key: redact_value(item, headers=headers) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_value(item, headers=headers) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item, headers=headers) for item in value)
    return value


class RedactionFilter(logging.Filter):
    """Redact secrets on the record so every handler sees the safe text."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.getMessage())
        record.args = None
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line, written to stdout."""

    def format(self, record: logging.LogRecord) -> str:
        message = redact_text(record.getMessage())
        if record.exc_info:
            message = f"{message}\n{redact_text(self.formatException(record.exc_info))}"
        elif record.exc_text:
            message = f"{message}\n{redact_text(record.exc_text)}"
        context = _context.get()
        payload = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "message": message,
            "request_id": None if context is None else context.request_id,
            "integration_id": None if context is None else context.integration_id,
            "job_id": None if context is None else context.job_id,
        }
        return json.dumps(payload, ensure_ascii=False)


def logging_config(level: str) -> dict[str, Any]:
    """Uvicorn ``log_config`` that writes the same JSON lines as the app."""

    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {"redact": {"()": "app.logging.RedactionFilter"}},
        "formatters": {"json": {"()": "app.logging.JsonFormatter"}},
        "handlers": {
            "stdout": {
                "class": "logging.StreamHandler",
                "formatter": "json",
                "filters": ["redact"],
                "stream": "ext://sys.stdout",
            }
        },
        "root": {"handlers": ["stdout"], "level": level},
        "loggers": {
            "uvicorn": {"handlers": ["stdout"], "level": level, "propagate": False},
            "uvicorn.error": {"level": level, "propagate": True},
            "uvicorn.access": {"handlers": ["stdout"], "level": level, "propagate": False},
        },
    }


def configure_logging(level: str) -> None:
    """Send process logs to stdout as JSON. Safe to call again after Alembic."""

    numeric = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric)

    json_handler = _json_handler(root)
    if json_handler is None:
        json_handler = logging.StreamHandler(sys.stdout)
        json_handler.setFormatter(JsonFormatter())
        json_handler.addFilter(RedactionFilter())
    json_handler.setLevel(numeric)

    kept: list[logging.Handler] = []
    for handler in root.handlers:
        if handler is json_handler:
            kept.append(handler)
        elif isinstance(handler, logging.StreamHandler) and not isinstance(
            handler.formatter, JsonFormatter
        ):
            continue
        else:
            kept.append(handler)
    if json_handler not in kept:
        kept.append(json_handler)
    root.handlers = kept

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "alembic"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
        if name.startswith("uvicorn"):
            logger.setLevel(numeric)
    # At DEBUG this package logs parts of what a caller sent.
    logging.getLogger("mcp").setLevel(max(numeric, logging.INFO))


def _json_handler(root: logging.Logger) -> logging.Handler | None:
    for handler in root.handlers:
        if isinstance(handler.formatter, JsonFormatter):
            return handler
    return None


def _secret_text(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value
    elif isinstance(value, (int, float)):
        text = str(value)
    else:
        text = json.dumps(value, separators=(",", ":"), default=str)
    return text or None


def _redact_header(match: re.Match[str]) -> str:
    quote = match.group(1)
    name = match.group(2)
    separator = match.group(3)
    value_quote = match.group(4) or ""
    already = match.group(6)
    if already:
        return match.group(0)
    return f"{quote}{name}{quote}{separator}{value_quote}{REDACTED}{value_quote}"
