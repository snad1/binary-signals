"""Alembic environment: online migrations only, URL from DATABASE_URL (or a connection passed in by tests)."""
import os
from logging.config import fileConfig

from alembic import context

import app.alerts.models  # noqa: F401  (registers the alert tables on Base.metadata)
from app.db import make_engine
from app.models import Base

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logging", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
        return
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set")
    with make_engine(url).connect() as con:
        context.configure(connection=con, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("offline mode is not supported; set DATABASE_URL and run online")
run()
