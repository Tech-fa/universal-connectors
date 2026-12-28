from __future__ import annotations

import argparse
import sys

import uvicorn

from app.db import configure_engine, dispose_engine, upgrade_to_head
from app.logging import configure_logging, logging_config
from app.settings import Settings, SettingsError, load_settings
from app.vault import VaultError, rotate_keys

DEFAULT_HOST = "0.0.0.0"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="connectors")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="Serve the API, docs, and Vue app")
    serve.add_argument("--host", default=DEFAULT_HOST)
    serve.add_argument("--port", type=int, default=None)
    serve.add_argument(
        "--reload",
        action="store_true",
        help="Reload the API process when backend files change",
    )
    subparsers.add_parser("migrate", help="Apply pending database migrations")
    subparsers.add_parser(
        "rotate-keys",
        help="Re-encrypt every integration data key with the first MASTER_KEYS value",
    )
    return parser


def load_runtime_settings() -> Settings:
    try:
        return load_settings()
    except SettingsError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc


def serve(host: str, port: int | None, reload: bool) -> None:
    settings = load_runtime_settings()
    listen_port = settings.PORT if port is None else port
    configure_logging(settings.LOG_LEVEL)
    uvicorn.run(
        "app.main:app",
        host=host,
        port=listen_port,
        reload=reload,
        log_level=settings.LOG_LEVEL.lower(),
        log_config=logging_config(settings.LOG_LEVEL),
        proxy_headers=True,
        forwarded_allow_ips=",".join(settings.TRUSTED_PROXIES),
    )


def migrate() -> None:
    settings = load_runtime_settings()
    configure_logging(settings.LOG_LEVEL)
    try:
        configure_engine(settings.DATABASE_URL)
        upgrade_to_head()
    except Exception:
        print("Migration failed. Check that Postgres is reachable.", file=sys.stderr)
        raise SystemExit(1) from None


def rotate() -> None:
    settings = load_runtime_settings()
    configure_logging(settings.LOG_LEVEL)
    try:
        configure_engine(settings.DATABASE_URL)
        upgrade_to_head()
        rotated = rotate_keys()
    except VaultError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    except Exception:
        # A database error can quote settings values, so its text is not shown.
        print("Key rotation failed. Check that Postgres is reachable.", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        dispose_engine()
    print(f"Data keys re-encrypted with the first MASTER_KEYS value: {rotated}")


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "serve":
        serve(host=args.host, port=args.port, reload=args.reload)
    elif args.command == "migrate":
        migrate()
    elif args.command == "rotate-keys":
        rotate()
