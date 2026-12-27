import asyncio
from contextlib import suppress
from logging.config import fileConfig
from typing import NoReturn

from alembic import context
from pydantic import ValidationError
from pydantic_settings import SettingsError
from sqlalchemy import Connection, pool
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import async_engine_from_config

from ecommerce_agent.core.settings import Settings
from ecommerce_agent.infrastructure.database.models import Base

config = context.config

if config.config_file_name is not None and config.file_config.has_section("loggers"):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

_MIGRATION_CONFIGURATION_ERROR = (
    "A valid database URL is required to run migrations."
)


class MigrationConfigurationError(RuntimeError):
    """Sanitized migration configuration failure."""


def _configuration_error() -> NoReturn:
    raise MigrationConfigurationError(_MIGRATION_CONFIGURATION_ERROR)


def _resolve_database_url() -> str:
    explicit_url = config.get_main_option("sqlalchemy.url")
    if explicit_url is not None and explicit_url.strip():
        return explicit_url

    settings: Settings | None = None
    with suppress(ValidationError, SettingsError):
        settings = Settings()
    if settings is None or settings.database_url is None:
        _configuration_error()

    database_url = settings.database_url.get_secret_value()
    if not database_url.strip():
        _configuration_error()
    parsed_url: URL | None = None
    with suppress(ArgumentError, TypeError, ValueError):
        parsed_url = make_url(database_url)
    if parsed_url is None or parsed_url.drivername != "postgresql+asyncpg":
        _configuration_error()
    return database_url


def run_migrations_offline(database_url: str) -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_sync_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations(database_url: str) -> None:
    engine_configuration = dict(
        config.get_section(config.config_ini_section, {})
    )
    engine_configuration["sqlalchemy.url"] = database_url
    engine = async_engine_from_config(
        engine_configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_sync_migrations)
    finally:
        await engine.dispose()


database_url = _resolve_database_url()

if context.is_offline_mode():
    run_migrations_offline(database_url)
else:
    asyncio.run(run_async_migrations(database_url))
