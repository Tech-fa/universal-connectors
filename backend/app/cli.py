from __future__ import annotations

import argparse
import sys

import uvicorn

from app.db import configure_engine, upgrade_to_head
from app.settings import Settings, SettingsError, load_settings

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
    uvicorn.run(
        "app.main:app",
        host=host,
        port=listen_port,
        reload=reload,
        log_level=settings.LOG_LEVEL.lower(),
        proxy_headers=True,
        forwarded_allow_ips=",".join(settings.TRUSTED_PROXIES),
    )


def migrate() -> None:
    settings = load_runtime_settings()
    try:
        configure_engine(settings.DATABASE_URL)
        upgrade_to_head()
    except Exception:
        print("Migration failed. Check that Postgres is reachable.", file=sys.stderr)
        raise SystemExit(1) from None


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "serve":
        serve(host=args.host, port=args.port, reload=args.reload)
    elif args.command == "migrate":
        migrate()
