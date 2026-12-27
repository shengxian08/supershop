"""Reset shared disposable test data before schema-only migration rollbacks."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


async def clear_test_business_data(database_url: str) -> None:
    # Paid inventory consumption cannot be represented by the pre-0017 schema.
    # Call before seeding the legacy rows that an upgrade test needs to preserve.
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as connection:
            if await connection.scalar(text("SELECT to_regclass('tenants') IS NOT NULL")):
                await connection.execute(text("TRUNCATE tenants CASCADE"))
    finally:
        await engine.dispose()
