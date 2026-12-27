"""Upgrade populated legacy drafts without changing published facts or other input."""

import asyncio
import json
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine

pytestmark = pytest.mark.integration


def test_populated_draft_specifications_upgrade_is_additive(postgres_url: str) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    command.upgrade(config, "head")
    command.downgrade(config, "20261022_0046")
    tenant, product = str(uuid4()), str(uuid4())

    async def rows(
        *, seed: bool = False, verify: bool = False
    ) -> tuple[dict[str, object], dict[str, object]]:
        engine = build_async_engine(DatabaseOptions(url=postgres_url))
        try:
            async with engine.begin() as conn:
                if seed:
                    await conn.execute(
                        text("INSERT INTO tenants(id) VALUES(:tenant)"), {"tenant": tenant}
                    )
                    await conn.execute(
                        text("""INSERT INTO products
                        (tenant_id,id,sku,name,description,price_minor,currency,
                         is_active,version,published_revision,specifications)
                        VALUES(:tenant,:id,'MIGRATION-SPEC','Published','Description',
                               12900,'CNY',true,4,2,CAST(:spec AS jsonb))"""),
                        {
                            "tenant": tenant,
                            "id": product,
                            "spec": json.dumps(
                                {
                                    "product_type": "headphones",
                                    "weight_g": 260,
                                    "source": "synthetic demo specifications",
                                }
                            ),
                        },
                    )
                    await conn.execute(
                        text("""INSERT INTO product_drafts
                        (tenant_id,product_id,name,description,price_minor,currency,revision)
                        VALUES(:tenant,:id,'Unpublished draft','Draft input',14900,'CNY',3)"""),
                        {"tenant": tenant, "id": product},
                    )
                published = await conn.scalar(
                    text("SELECT to_jsonb(p) FROM products p WHERE tenant_id=:tenant AND id=:id"),
                    {"tenant": tenant, "id": product},
                )
                draft = await conn.scalar(
                    text(
                        "SELECT to_jsonb(d) FROM product_drafts d "
                        "WHERE tenant_id=:tenant AND product_id=:id"
                    ),
                    {"tenant": tenant, "id": product},
                )
                if verify:
                    assert draft["specifications"] is None
                    with pytest.raises(IntegrityError):
                        async with conn.begin_nested():
                            await conn.execute(
                                text(
                                "UPDATE product_drafts SET specifications='[]'::jsonb "
                                "WHERE tenant_id=:tenant"
                                ),
                                {"tenant": tenant},
                            )
                    with pytest.raises(IntegrityError):
                        async with conn.begin_nested():
                            await conn.execute(
                                text(
                                "UPDATE product_drafts SET specifications="
                                "jsonb_build_object('material',repeat('x',2100)) "
                                "WHERE tenant_id=:tenant"
                                ),
                                {"tenant": tenant},
                            )
                return published, draft
        finally:
            await engine.dispose()

    before = asyncio.run(rows(seed=True))
    command.upgrade(config, "20261023_0047")
    after = asyncio.run(rows(verify=True))
    assert after[0] == before[0]
    assert after[1] == {**before[1], "specifications": None}
    command.downgrade(config, "20261022_0046")
    assert asyncio.run(rows()) == before
    command.upgrade(config, "head")
