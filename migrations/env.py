"""Alembic environment. The database URL comes from DATABASE_URL, never from a file."""

import os

from alembic import context
from sqlalchemy import engine_from_config, pool

target_metadata = None


def run_migrations_online() -> None:
    connectable = engine_from_config(
        {"sqlalchemy.url": os.environ["DATABASE_URL"]},
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
