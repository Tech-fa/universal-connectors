from __future__ import annotations

import base64
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from app.settings import SettingsError, load_settings
from conftest import CONNECTORS_BIN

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
)

VALID_MASTER_KEY = base64.standard_b64encode(bytes(range(32))).decode("ascii")
SHORT_MASTER_KEY = base64.standard_b64encode(bytes(range(16))).decode("ascii")


def valid_values(**overrides: str) -> dict[str, str]:
    values = {
        "DATABASE_URL": "postgresql://connectors@localhost:5432/connectors",
        "MASTER_KEYS": VALID_MASTER_KEY,
        "PUBLIC_URL": "http://localhost:8000",
        "ADMIN_EMAIL": "admin@example.com",
        "ADMIN_PASSWORD": "test-admin-password",
        "PORT": "9000",
        "LOG_LEVEL": "DEBUG",
    }
    values.update(overrides)
    return values


def write_dotenv(path: Path, values: Mapping[str, str]) -> Path:
    path.write_text(
        "".join(f"{name}={value}\n" for name, value in values.items()),
        encoding="utf-8",
    )
    return path


def isolated_environ(values: Mapping[str, str] | None = None) -> dict[str, str]:
    environ = {
        key: value
        for key, value in os.environ.items()
        if key not in SETTING_NAMES
    }
    if values:
        environ.update(values)
    return environ


def serve_env(values: Mapping[str, str]) -> dict[str, str]:
    return isolated_environ(values)


def run_serve(environ: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CONNECTORS_BIN), "serve", "--host", "127.0.0.1", "--port", "8000"],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(environ),
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_loads_env_and_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dotenv_values = valid_values(
        DATABASE_URL="postgresql://from-dotenv@localhost:5432/connectors",
        PUBLIC_URL="https://dotenv.example",
        PORT="8100",
        LOG_LEVEL="WARNING",
    )
    env_file = write_dotenv(tmp_path / ".env", dotenv_values)
    process_values = {
        "MASTER_KEYS": VALID_MASTER_KEY,
        "ADMIN_EMAIL": "process@example.com",
        "ADMIN_PASSWORD": "process-admin-password",
        "PUBLIC_URL": "http://from-process.example",
    }
    monkeypatch.chdir(tmp_path)

    settings = load_settings(
        environ=isolated_environ(process_values),
        env_file=env_file,
    )

    assert settings.DATABASE_URL == "postgresql://from-dotenv@localhost:5432/connectors"
    assert settings.MASTER_KEYS == (bytes(range(32)),)
    assert settings.PUBLIC_URL == "http://from-process.example"
    assert settings.ADMIN_EMAIL == "process@example.com"
    assert settings.ADMIN_PASSWORD == "process-admin-password"
    assert settings.PORT == 8100
    assert settings.LOG_LEVEL == "WARNING"

    for name in SETTING_NAMES:
        assert hasattr(settings, name)


def test_missing_database_url() -> None:
    values = valid_values()
    del values["DATABASE_URL"]

    with pytest.raises(SettingsError) as raised:
        load_settings(environ=isolated_environ(values), env_file=None)

    message = str(raised.value)
    assert "DATABASE_URL" in message
    assert "Postgres" in message or "postgres" in message.lower()

    result = run_serve(serve_env(values))
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "DATABASE_URL" in combined
    assert "Postgres" in combined or "postgres" in combined.lower()
    assert result.stderr
    assert "DATABASE_URL" in result.stderr


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DATABASE_URL", "mysql://localhost/connectors"),
        ("DATABASE_URL", "postgresql://user:p[ss@localhost:5432/connectors"),
        ("PUBLIC_URL", "localhost:8000"),
        ("PUBLIC_URL", "http://[bad"),
        ("PUBLIC_URL", "http://:8000"),
        ("PUBLIC_URL", "http://localhost:abc"),
    ],
)
def test_invalid_url_names_variable(name: str, value: str) -> None:
    with pytest.raises(SettingsError) as raised:
        load_settings(environ=valid_values(**{name: value}), env_file=None)

    assert raised.value.variable == name
    assert f"Set {name} to" in str(raised.value)


def test_master_key_wrong_length() -> None:
    values = valid_values(MASTER_KEYS=SHORT_MASTER_KEY)

    with pytest.raises(SettingsError) as raised:
        load_settings(environ=isolated_environ(values), env_file=None)

    message = str(raised.value)
    assert "MASTER_KEYS" in message
    assert "32 bytes" in message

    result = run_serve(serve_env(values))
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "MASTER_KEYS" in combined
    assert "32 bytes" in combined
    assert "MASTER_KEYS" in result.stderr


def test_admin_pair_required_together() -> None:
    values = valid_values()
    del values["ADMIN_PASSWORD"]

    with pytest.raises(SettingsError) as raised:
        load_settings(environ=isolated_environ(values), env_file=None)

    message = str(raised.value)
    assert "ADMIN_PASSWORD" in message

    result = run_serve(serve_env(values))
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "ADMIN_PASSWORD" in combined
    assert "ADMIN_PASSWORD" in result.stderr
