from __future__ import annotations

import base64
import binascii
import ipaddress
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field

SETTING_NAMES = (
    "DATABASE_URL",
    "MASTER_KEYS",
    "PUBLIC_URL",
    "ADMIN_EMAIL",
    "ADMIN_PASSWORD",
    "PORT",
    "LOG_LEVEL",
    "CORS_ORIGINS",
    "TRUSTED_PROXIES",
    "CALL_LOG_RETENTION_DAYS",
    "ALLOW_PRIVATE_WEBHOOKS",
)
DEFAULT_PORT = 8000
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_CALL_LOG_RETENTION_DAYS = 30
MAX_CALL_LOG_RETENTION_DAYS = 3650
ALLOWED_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
POSTGRES_SCHEMES = ("postgres", "postgresql")
MASTER_KEY_BYTES = 32

_UNSET = object()
_cached_settings: Settings | None = None


class SettingsError(Exception):
    """Raised when a required setting is missing or invalid."""

    def __init__(self, variable: str, fix: str) -> None:
        self.variable = variable
        self.fix = fix
        super().__init__(f"{variable} is missing or invalid. {fix}")


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    DATABASE_URL: str = Field(repr=False)
    MASTER_KEYS: tuple[bytes, ...] = Field(repr=False)
    PUBLIC_URL: str
    ADMIN_EMAIL: str | None = None
    ADMIN_PASSWORD: str | None = Field(default=None, repr=False)
    PORT: int = DEFAULT_PORT
    LOG_LEVEL: str = DEFAULT_LOG_LEVEL
    CORS_ORIGINS: tuple[str, ...] = ()
    TRUSTED_PROXIES: tuple[str, ...] = ()
    CALL_LOG_RETENTION_DAYS: int = DEFAULT_CALL_LOG_RETENTION_DAYS
    ALLOW_PRIVATE_WEBHOOKS: bool = False
    master_keys_raw: str = Field(repr=False)

    @property
    def active_master_key(self) -> bytes:
        return self.MASTER_KEYS[0]


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def discover_env_file() -> Path | None:
    for candidate in (Path.cwd() / ".env", repo_root() / ".env"):
        if candidate.is_file():
            return candidate
    return None


def _read_dotenv(env_file: Path | None) -> dict[str, str]:
    if env_file is None or not env_file.is_file():
        return {}
    loaded: dict[str, str] = {}
    for key, value in dotenv_values(env_file).items():
        if key in SETTING_NAMES and value is not None:
            loaded[key] = value
    return loaded


def _merged_values(
    environ: Mapping[str, str],
    env_file: Path | None,
) -> dict[str, str]:
    merged = _read_dotenv(env_file)
    for name in SETTING_NAMES:
        if name in environ:
            merged[name] = environ[name]
    return merged


def _raw(values: Mapping[str, str], name: str) -> str | None:
    if name not in values:
        return None
    stripped = values[name].strip()
    return stripped or None


def _require(values: Mapping[str, str], name: str, fix: str) -> str:
    value = _raw(values, name)
    if value is None:
        raise SettingsError(name, fix)
    return value


def _parse_database_url(values: Mapping[str, str]) -> str:
    value = _require(
        values,
        "DATABASE_URL",
        "Set DATABASE_URL to a Postgres URL, for example postgresql://user:password@localhost:5432/connectors.",
    )
    try:
        scheme = urlparse(value).scheme.lower()
    except ValueError as exc:
        raise SettingsError(
            "DATABASE_URL",
            "Set DATABASE_URL to a valid Postgres URL and percent-encode special characters in the password, "
            "for example [ as %5B.",
        ) from exc
    if scheme not in POSTGRES_SCHEMES and not scheme.startswith("postgresql+"):
        raise SettingsError(
            "DATABASE_URL",
            "Set DATABASE_URL to a Postgres URL, for example postgresql://user:password@localhost:5432/connectors.",
        )
    return value


def _decode_master_key(raw_key: str) -> bytes:
    try:
        decoded = base64.b64decode(raw_key, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SettingsError(
            "MASTER_KEYS",
            "Set MASTER_KEYS to one or more comma-separated standard-base64 values; each key must decode to 32 bytes.",
        ) from exc
    if len(decoded) != MASTER_KEY_BYTES:
        raise SettingsError(
            "MASTER_KEYS",
            "Each MASTER_KEYS value must decode to 32 bytes. Generate a 32-byte key and encode it with standard base64.",
        )
    return decoded


def _parse_master_keys(values: Mapping[str, str]) -> tuple[str, tuple[bytes, ...]]:
    raw = _require(
        values,
        "MASTER_KEYS",
        "Set MASTER_KEYS to one or more comma-separated standard-base64 values; each key must decode to 32 bytes.",
    )
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        raise SettingsError(
            "MASTER_KEYS",
            "Set MASTER_KEYS to one or more comma-separated standard-base64 values; each key must decode to 32 bytes.",
        )
    decoded = tuple(_decode_master_key(part) for part in parts)
    return raw, decoded


def _parse_public_url(values: Mapping[str, str]) -> str:
    fix = "Set PUBLIC_URL to an absolute http or https URL, for example http://localhost:8000."
    value = _require(values, "PUBLIC_URL", fix)
    try:
        parsed = urlparse(value)
        # Reading .port raises ValueError when the port is not a number from 0 to 65535.
        valid = parsed.scheme.lower() in {"http", "https"} and bool(parsed.hostname) and parsed.port != 0
    except ValueError as exc:
        raise SettingsError("PUBLIC_URL", fix) from exc
    if not valid:
        raise SettingsError("PUBLIC_URL", fix)
    return value


def _parse_admin_pair(values: Mapping[str, str]) -> tuple[str | None, str | None]:
    email = _raw(values, "ADMIN_EMAIL")
    password = _raw(values, "ADMIN_PASSWORD")
    if email and not password:
        raise SettingsError(
            "ADMIN_PASSWORD",
            "Set ADMIN_PASSWORD when ADMIN_EMAIL is set, or unset both.",
        )
    if password and not email:
        raise SettingsError(
            "ADMIN_EMAIL",
            "Set ADMIN_EMAIL when ADMIN_PASSWORD is set, or unset both.",
        )
    return email, password


def _parse_port(values: Mapping[str, str]) -> int:
    raw = _raw(values, "PORT")
    if raw is None:
        return DEFAULT_PORT
    try:
        port = int(raw)
    except ValueError as exc:
        raise SettingsError("PORT", "Set PORT to an integer from 1 to 65535.") from exc
    if port < 1 or port > 65535:
        raise SettingsError("PORT", "Set PORT to an integer from 1 to 65535.")
    return port


def _parse_call_log_retention_days(values: Mapping[str, str]) -> int:
    raw = _raw(values, "CALL_LOG_RETENTION_DAYS")
    if raw is None:
        return DEFAULT_CALL_LOG_RETENTION_DAYS
    fix = f"Set CALL_LOG_RETENTION_DAYS to an integer from 1 to {MAX_CALL_LOG_RETENTION_DAYS}."
    try:
        days = int(raw)
    except ValueError as exc:
        raise SettingsError("CALL_LOG_RETENTION_DAYS", fix) from exc
    if days < 1 or days > MAX_CALL_LOG_RETENTION_DAYS:
        raise SettingsError("CALL_LOG_RETENTION_DAYS", fix)
    return days


def _parse_allow_private_webhooks(values: Mapping[str, str]) -> bool:
    raw = (_raw(values, "ALLOW_PRIVATE_WEBHOOKS") or "false").lower()
    if raw not in {"true", "false"}:
        raise SettingsError("ALLOW_PRIVATE_WEBHOOKS", "Set ALLOW_PRIVATE_WEBHOOKS to true or false.")
    return raw == "true"


def _parse_cors_origins(values: Mapping[str, str]) -> tuple[str, ...]:
    raw = _raw(values, "CORS_ORIGINS")
    if raw is None:
        return ()
    origins: list[str] = []
    for part in raw.split(","):
        origin = part.strip()
        if not origin:
            continue
        if origin == "*":
            raise SettingsError(
                "CORS_ORIGINS",
                "Set CORS_ORIGINS to a comma-separated list of origins such as https://app.example. A * wildcard is refused.",
            )
        try:
            parsed = urlparse(origin)
            valid = (
                parsed.scheme.lower() in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.path in {"", "/"}
                and not parsed.params
                and not parsed.query
                and not parsed.fragment
                and parsed.username is None
                and parsed.password is None
            )
        except ValueError as exc:
            raise SettingsError(
                "CORS_ORIGINS",
                "Set CORS_ORIGINS to a comma-separated list of http or https origins, for example https://app.example.",
            ) from exc
        if not valid:
            raise SettingsError(
                "CORS_ORIGINS",
                "Set CORS_ORIGINS to a comma-separated list of http or https origins, for example https://app.example.",
            )
        origins.append(origin.rstrip("/"))
    return tuple(origins)


def _parse_trusted_proxies(values: Mapping[str, str]) -> tuple[str, ...]:
    raw = _raw(values, "TRUSTED_PROXIES")
    if raw is None:
        return ()
    proxies: list[str] = []
    fix = "Set TRUSTED_PROXIES to a comma-separated list of proxy IP addresses or CIDR ranges, for example 127.0.0.1,10.0.0.0/8."
    for part in raw.split(","):
        proxy = part.strip()
        if not proxy:
            continue
        try:
            if "/" in proxy:
                ipaddress.ip_network(proxy, strict=False)
            else:
                ipaddress.ip_address(proxy)
        except ValueError as exc:
            raise SettingsError("TRUSTED_PROXIES", fix) from exc
        proxies.append(proxy)
    return tuple(proxies)


def _parse_log_level(values: Mapping[str, str]) -> str:
    raw = _raw(values, "LOG_LEVEL")
    if raw is None:
        return DEFAULT_LOG_LEVEL
    level = raw.upper()
    if level not in ALLOWED_LOG_LEVELS:
        allowed = ", ".join(ALLOWED_LOG_LEVELS)
        raise SettingsError("LOG_LEVEL", f"Set LOG_LEVEL to one of: {allowed}.")
    return level


def load_settings(
    environ: Mapping[str, str] | None = None,
    env_file: str | Path | None | Any = _UNSET,
) -> Settings:
    source = os.environ if environ is None else environ
    if env_file is _UNSET:
        resolved_file = discover_env_file()
    elif env_file is None:
        resolved_file = None
    else:
        resolved_file = Path(env_file)

    values = _merged_values(source, resolved_file)
    master_keys_raw, master_keys = _parse_master_keys(values)
    admin_email, admin_password = _parse_admin_pair(values)
    return Settings(
        DATABASE_URL=_parse_database_url(values),
        MASTER_KEYS=master_keys,
        PUBLIC_URL=_parse_public_url(values),
        ADMIN_EMAIL=admin_email,
        ADMIN_PASSWORD=admin_password,
        PORT=_parse_port(values),
        LOG_LEVEL=_parse_log_level(values),
        CORS_ORIGINS=_parse_cors_origins(values),
        TRUSTED_PROXIES=_parse_trusted_proxies(values),
        CALL_LOG_RETENTION_DAYS=_parse_call_log_retention_days(values),
        ALLOW_PRIVATE_WEBHOOKS=_parse_allow_private_webhooks(values),
        master_keys_raw=master_keys_raw,
    )


def get_settings() -> Settings:
    global _cached_settings
    if _cached_settings is None:
        _cached_settings = load_settings()
    return _cached_settings


def reset_settings_cache() -> None:
    global _cached_settings
    _cached_settings = None
