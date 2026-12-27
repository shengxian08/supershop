from functools import partial
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.catalog_access import (
    CatalogAccessError,
    change_catalog_access,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_explicit_grant_and_revoke_are_atomic_audited_and_idempotent(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    change = partial(
        change_catalog_access,
        factory,
        tenant_id=owner.tenant_id,
        customer_id=owner.customer_id,
        actor_subject=owner.subject,
        role="catalog_manager",
        reason="initial operator grant",
    )
    try:
        assert await change(is_active=True)
        assert not await change(is_active=True)
        assert await change(is_active=False)
        assert not await change(is_active=False)
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM catalog_membership_events WHERE tenant_id=:tenant"),
                    {"tenant": owner.tenant_id},
                )
                == 2
            )
            assert (
                await connection.scalar(
                    text("SELECT is_active FROM catalog_memberships WHERE tenant_id=:tenant"),
                    {"tenant": owner.tenant_id},
                )
                is False
            )
    finally:
        await engine.dispose()


async def test_grant_never_creates_unknown_customer_or_accepts_arbitrary_role(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    change = partial(
        change_catalog_access,
        factory,
        tenant_id=owner.tenant_id,
        actor_subject=owner.subject,
        is_active=True,
        reason="test missing customer",
    )
    try:
        with pytest.raises(ValueError, match=r"invalid|Invalid"):
            await change(customer_id=owner.customer_id, role="superadmin")
        with pytest.raises(CatalogAccessError):
            await change(customer_id=uuid4(), role="catalog_manager")
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM catalog_memberships WHERE tenant_id=:tenant"),
                    {"tenant": owner.tenant_id},
                )
                == 0
            )
    finally:
        await engine.dispose()
