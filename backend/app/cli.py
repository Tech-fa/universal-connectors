from __future__ import annotations

import argparse
import getpass
import sys

import uvicorn
from sqlalchemy import select

from app.auth.models import User
from app.auth.service import find_user_by_email, normalize_email, set_password
from app.db import configure_engine, dispose_engine, get_session_factory, upgrade_to_head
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
    reset = subparsers.add_parser(
        "reset-password", help="Set a new password for a person who cannot sign in, and end their sessions"
    )
    reset.add_argument("email", help="The email the person signs in with")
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


class ResetRefused(Exception):
    """The password was not changed, for a reason to show."""


def _read_new_password() -> str:
    """Ask twice without showing it, or read one line when input is piped in."""

    if sys.stdin.isatty():
        password = getpass.getpass("New password: ")
        if getpass.getpass("New password again: ") != password:
            raise ResetRefused("The two passwords are not the same. Nothing was changed.")
    else:
        try:
            # As bytes, so that the language settings of the shell do not change the password.
            password = sys.stdin.buffer.readline().decode().rstrip("\r\n")
        except UnicodeError:
            raise ResetRefused("The password is not valid UTF-8 text. Nothing was changed.") from None
    if not password:
        raise ResetRefused("The password is empty. Nothing was changed.")
    return password


def _check_person(email: str) -> None:
    with get_session_factory()() as db:
        if find_user_by_email(db, normalize_email(email)) is not None:
            return
        known = db.scalars(select(User.email).order_by(User.created_at)).all()
    if not known:
        raise ResetRefused("There is no account yet. Open the web app to create the first admin.")
    raise ResetRefused(f"Nobody signs in with {email}. The accounts are: {', '.join(known)}")


def _store_password(email: str, password: str) -> int:
    with get_session_factory().begin() as db:
        # Locked, so that a sign-in with the old password cannot finish after this.
        user = db.scalar(select(User).where(User.email == normalize_email(email)).with_for_update())
        if user is None:
            raise ResetRefused(f"The account of {email} was removed in the meantime.")
        return set_password(db, user, password)


def reset_password(email: str) -> None:
    settings = load_runtime_settings()
    configure_logging(settings.LOG_LEVEL)
    try:
        configure_engine(settings.DATABASE_URL)
        upgrade_to_head()
        _check_person(email)
        ended = _store_password(email, _read_new_password())
    except ResetRefused as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    except (EOFError, KeyboardInterrupt):
        print("\nStopped. Nothing was changed.", file=sys.stderr)
        raise SystemExit(1) from None
    except Exception:
        # A database error can quote settings values, so its text is not shown.
        print("The password was not changed. Check that Postgres is reachable.", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        dispose_engine()
    print(f"Password changed. Sessions ended: {ended}")


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "serve":
        serve(host=args.host, port=args.port, reload=args.reload)
    elif args.command == "migrate":
        migrate()
    elif args.command == "rotate-keys":
        rotate()
    elif args.command == "reset-password":
        reset_password(args.email)
