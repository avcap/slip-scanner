from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy import create_engine, pool

from slip_scanner.config import load_settings
from slip_scanner.db.models import Base
from slip_scanner.db.partitions import is_partition

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def database_url() -> str:
    """The migration tests pass their own URL; everything else uses DATABASE_URL."""
    return config.attributes.get("database_url") or load_settings().database_url


def include_object(item: Any, name: str | None, type_: str, reflected: bool, compare_to: object) -> bool:
    """Hide partitions from autogenerate, along with the foreign key copy Postgres keeps for each one.

    They are created at run time, so autogenerate would otherwise try to drop them.
    """
    if type_ == "table":
        return not is_partition(item.name)
    if type_ == "foreign_key_constraint" and reflected:
        return not is_partition(item.referred_table.name)
    return True


def run_offline() -> None:
    context.configure(url=database_url(), target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata, include_object=include_object)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
