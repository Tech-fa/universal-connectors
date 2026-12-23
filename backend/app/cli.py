from __future__ import annotations

import argparse
import sys

import uvicorn

from app.settings import SettingsError, load_settings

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
    return parser


def serve(host: str, port: int | None, reload: bool) -> None:
    try:
        settings = load_settings()
    except SettingsError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc

    listen_port = settings.PORT if port is None else port
    uvicorn.run(
        "app.main:app",
        host=host,
        port=listen_port,
        reload=reload,
        log_level=settings.LOG_LEVEL.lower(),
    )


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "serve":
        serve(host=args.host, port=args.port, reload=args.reload)
