import asyncio
import io
import logging
import traceback
from collections.abc import Sequence

import pytest
import sqlalchemy.ext.asyncio
from alembic import command, context
from alembic.config import Config
from sqlalchemy import MetaData, inspect
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import Pool

from tests.integration.database.migration_data import clear_test_business_data

EXPECTED_TABLES = {
    "account_users",
    "account_tokens",
    "account_rate_limits",
    "customer_hidden_orders",
    "catalog_product_deletions",
    "agent_policies",
    "agent_aftersale_proposals",
    "cart_proposals",
    "alembic_version",
    "agent_sessions",
    "agent_runs",
    "agent_run_usage_archive",
    "agent_run_steps",
    "operational_recovery_state",
    "conversation_turns",
    "customers",
    "customer_address_books",
    "customer_address_receipts",
    "order_items",
    "orders",
    "products",
    "product_drafts",
    "product_audit_events",
    "catalog_memberships",
    "catalog_membership_events",
    "catalog_command_receipts",
    "browser_login_pending",
    "browser_sessions",
    "identity_subject_bindings",
    "image_assets",
    "image_asset_audit",
    "image_blob_attempts",
    "image_jobs",
    "catalog_proposals",
    "image_proposals",
    "inventory",
    "inventory_events",
    "purchase_carts",
    "purchase_cart_items",
    "purchase_receipts",
    "order_checkouts",
    "payments",
    "payment_events",
    "fulfillment_actions",
    "dispatch_proposals",
    "payment_rechecks",
    "portfolio_synthetic_refunds",
    "merchant_order_notifications",
    "merchant_notification_reads",
    "aftersales",
    "refunds",
    "refund_notifications",
    "refund_rechecks",
    "trade_reconciliations",
    "trade_reconciliation_entries",
    "reconciliation_review_cases",
    "reconciliation_review_events",
    "aftersale_events",
    "aftersale_receipts",
    "stock_reservations",
    "shipment_events",
    "shipments",
    "tenants",
}
MIGRATION_CONFIGURATION_SENTINEL = "task-5-migration-config-must-never-leak"


def config_without_explicit_url(*, output_buffer: io.StringIO | None = None) -> Config:
    config = Config("alembic.ini", output_buffer=output_buffer)
    config.remove_main_option("sqlalchemy.url")
    return config


def percent_encoded_password_url(database_url: str) -> str:
    scheme, remainder = database_url.split("://", maxsplit=1)
    credentials, location = remainder.split("@", maxsplit=1)
    username, password = credentials.split(":", maxsplit=1)
    assert "e" in password
    encoded_password = password.replace("e", "%65", 1)
    return f"{scheme}://{username}:{encoded_password}@{location}"


async def schema_snapshot(database_url: str) -> tuple[set[str], Sequence[Sequence[str]]]:
    def inspect_schema(connection: Connection) -> tuple[set[str], Sequence[Sequence[str]]]:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        constraints = (
            [
                constraint["column_names"]
                for constraint in inspector.get_unique_constraints("orders")
            ]
            if "orders" in tables
            else ()
        )
        return tables, constraints

    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(inspect_schema)
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_initial_migration_upgrades_downgrades_and_reupgrades(postgres_url: str) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)

    command.upgrade(config, "head")
    tables, order_unique_constraints = asyncio.run(schema_snapshot(postgres_url))

    assert tables == EXPECTED_TABLES
    assert ["tenant_id", "order_no"] in order_unique_constraints
    command.check(config)

    asyncio.run(clear_test_business_data(postgres_url))
    command.downgrade(config, "base")
    tables_after_downgrade, _ = asyncio.run(schema_snapshot(postgres_url))
    assert tables_after_downgrade == {"alembic_version"}

    command.upgrade(config, "head")


@pytest.mark.integration
def test_settings_database_url_fallback_runs_migrations(
    postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ECOMMERCE_AGENT_DATABASE_URL", postgres_url)
    config = config_without_explicit_url()

    command.upgrade(config, "head")

    tables, _ = asyncio.run(schema_snapshot(postgres_url))
    assert tables == EXPECTED_TABLES
    command.check(config)


@pytest.mark.integration
def test_explicit_database_url_wins_without_constructing_invalid_settings(
    postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "ECOMMERCE_AGENT_DATABASE_POOL_SIZE",
        MIGRATION_CONFIGURATION_SENTINEL,
    )
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)

    command.upgrade(config, "head")

    tables, _ = asyncio.run(schema_snapshot(postgres_url))
    assert tables == EXPECTED_TABLES


@pytest.mark.integration
def test_percent_encoded_settings_url_connects_and_is_shared_online_offline(
    postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encoded_url = percent_encoded_password_url(postgres_url)
    monkeypatch.setenv("ECOMMERCE_AGENT_DATABASE_URL", encoded_url)
    captured_online_urls: list[str] = []
    captured_offline_urls: list[str] = []
    real_engine_builder = sqlalchemy.ext.asyncio.async_engine_from_config
    real_context_configure = context.configure

    def capture_engine_url(
        configuration: dict[str, object],
        *,
        prefix: str,
        poolclass: type[Pool],
    ) -> AsyncEngine:
        configured_url = configuration["sqlalchemy.url"]
        assert isinstance(configured_url, str)
        captured_online_urls.append(configured_url)
        return real_engine_builder(
            configuration,
            prefix=prefix,
            poolclass=poolclass,
        )

    monkeypatch.setattr(
        sqlalchemy.ext.asyncio,
        "async_engine_from_config",
        capture_engine_url,
    )
    command.upgrade(config_without_explicit_url(), "head")

    def capture_offline_url(
        *,
        url: str,
        target_metadata: MetaData,
        literal_binds: bool,
        dialect_opts: dict[str, str],
        compare_type: bool,
    ) -> None:
        captured_offline_urls.append(url)
        real_context_configure(
            url=url,
            target_metadata=target_metadata,
            literal_binds=literal_binds,
            dialect_opts=dialect_opts,
            compare_type=compare_type,
        )

    monkeypatch.setattr(context, "configure", capture_offline_url)
    output = io.StringIO()
    command.upgrade(config_without_explicit_url(output_buffer=output), "head", sql=True)

    assert captured_online_urls == [encoded_url]
    assert captured_offline_urls == [encoded_url]
    assert "CREATE TABLE" in output.getvalue()


@pytest.mark.integration
@pytest.mark.parametrize(
    "environment",
    (
        {
            "ECOMMERCE_AGENT_DATABASE_POOL_SIZE": MIGRATION_CONFIGURATION_SENTINEL,
        },
        {
            "ECOMMERCE_AGENT_DATABASE_URL": (
                "postgresql+asyncpg://app:password@localhost:"
                f"{MIGRATION_CONFIGURATION_SENTINEL}/ecommerce"
            ),
        },
        {
            "ECOMMERCE_AGENT_DATABASE_URL": (
                f"sqlite+aiosqlite:///{MIGRATION_CONFIGURATION_SENTINEL}.db"
            ),
        },
    ),
    ids=("invalid-settings", "malformed-database-url", "wrong-database-driver"),
)
def test_invalid_settings_raise_fixed_error_without_secret_context(
    environment: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv("ECOMMERCE_AGENT_DATABASE_URL", raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)

    with pytest.raises(RuntimeError) as captured:
        command.upgrade(config_without_explicit_url(), "head")

    error = captured.value
    logging.getLogger("tests.migrations.security").error(
        "sanitized migration configuration failure",
        exc_info=(type(error), error, error.__traceback__),
    )
    rendered = (
        str(error),
        repr(error),
        "".join(traceback.format_exception(error)),
        caplog.text,
    )
    assert type(error).__name__ == "MigrationConfigurationError"
    assert str(error) == "A valid database URL is required to run migrations."
    assert error.__cause__ is None
    assert error.__context__ is None
    assert all(MIGRATION_CONFIGURATION_SENTINEL not in value for value in rendered)
    assert all("password" not in value for value in rendered)
