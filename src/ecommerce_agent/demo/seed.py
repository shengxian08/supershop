"""Explicit, allowlisted, transactional seed for synthetic demo tenants only."""

import asyncio
from uuid import UUID

from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.demo.fixtures import DEMO_TENANTS, fixture_records
from ecommerce_agent.infrastructure.database.models import Base, TenantRow

SEED_FAILURE_MESSAGE = "Demo seed failed; check the explicit demo tenant and configuration."


class DemoSeedError(Exception):
    def __init__(self) -> None:
        super().__init__(SEED_FAILURE_MESSAGE)


async def seed_demo_tenant(
    factory: async_sessionmaker[AsyncSession],
    tenant_id: UUID,
    *,
    timeout_seconds: float = 5.0,
) -> None:
    if (
        not isinstance(tenant_id, UUID)
        or tenant_id not in DEMO_TENANTS
        or isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not 0.001 <= timeout_seconds <= 60
    ):
        raise DemoSeedError()
    try:
        async with asyncio.timeout(timeout_seconds):
            async with factory() as session, session.begin():
                milliseconds = int(timeout_seconds * 1000)
                await session.execute(text(f"SET LOCAL statement_timeout = '{milliseconds}ms'"))
                await session.execute(text(f"SET LOCAL lock_timeout = '{milliseconds}ms'"))
                # Per-tenant lock also serializes first seed when no tenant row exists yet.
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"),
                    {"key": tenant_id.int & ((1 << 63) - 1)},
                )
                existing = await session.scalar(
                    select(TenantRow.id).where(TenantRow.id == tenant_id)
                )
                records = fixture_records(tenant_id)
                if existing is not None:
                    # No row is updated or repaired. Validate both ownership anchors and
                    # every required canonical fixture before recognizing initialized data.
                    for record in records:
                        table = Base.metadata.tables[record.table]
                        where = [
                            column == record.values[column.name]
                            for column in table.primary_key.columns
                        ]
                        row = (
                            (await session.execute(select(table).where(*where)))
                            .mappings()
                            .one_or_none()
                        )
                        if row is None or any(
                            row[name] != value for name, value in record.values.items()
                        ):
                            raise DemoSeedError()
                    return
                for record in records:
                    table = Base.metadata.tables[record.table]
                    await session.execute(insert(table).values(**record.values))
    except Exception:
        pass
    else:
        return
    # Raise outside the caught exception block: neither cause nor context contains SQL/URLs.
    raise DemoSeedError()
