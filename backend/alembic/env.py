from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app import first_run as first_run_models  # noqa: F401
from app import idempotency as idempotency_models  # noqa: F401
from app import oauth as oauth_models  # noqa: F401
from app import vault as vault_models  # noqa: F401
from app.alerts import models as alert_models  # noqa: F401
from app.api_keys import models as api_key_models  # noqa: F401
from app.auth import models as auth_models  # noqa: F401
from app.call_log import models as call_log_models  # noqa: F401
from app.db import Base, sqlalchemy_database_url
from app.integrations import models as integration_models  # noqa: F401
from app.jobs import models as job_models  # noqa: F401
from app.jobs.models import SyncRun, SyncState  # noqa: F401
from app.settings import load_settings
from app.store import models as store_models  # noqa: F401
from app.webhooks import models as webhook_models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    # Migrations run inside the server process: keep uvicorn's loggers enabled.
    fileConfig(config.config_file_name, disable_existing_loggers=False)
    from app.logging import configure_logging
    from app.settings import get_settings

    try:
        configure_logging(get_settings().LOG_LEVEL)
    except Exception:
        configure_logging("INFO")

target_metadata = Base.metadata

database_url = sqlalchemy_database_url(load_settings().DATABASE_URL)
config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
