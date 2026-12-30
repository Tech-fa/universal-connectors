from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.settings import get_settings

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base for later domain tables."""


def sqlalchemy_database_url(database_url: str) -> str:
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql", "postgresql+psycopg2"}:
        url = url.set(drivername="postgresql+psycopg")
    return url.render_as_string(hide_password=False)


def find_alembic_ini() -> Path:
    package_dir = Path(__file__).resolve().parent
    candidates = (
        package_dir.parent / "alembic.ini",
        Path.cwd() / "alembic.ini",
        Path.cwd() / "backend" / "alembic.ini",
        package_dir.parent.parent / "backend" / "alembic.ini",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Alembic configuration alembic.ini was not found.")


def alembic_config(database_url: str | None = None) -> Config:
    config = Config(str(find_alembic_ini()))
    url = sqlalchemy_database_url(database_url or get_settings().DATABASE_URL)
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def configure_engine(database_url: str | None = None) -> Engine:
    global _engine, _session_factory
    dispose_engine()
    url = sqlalchemy_database_url(database_url or get_settings().DATABASE_URL)
    _engine = create_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=True,  # an error in the log must not show search words or stored data
        connect_args={"connect_timeout": 3},
    )
    _session_factory = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        return configure_engine()
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    if _session_factory is None:
        configure_engine()
    assert _session_factory is not None
    return _session_factory


def get_session() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


def upgrade_to_head() -> None:
    command.upgrade(alembic_config(), "head")


def database_reachable() -> bool:
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
