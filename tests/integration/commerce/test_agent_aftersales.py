import asyncio
import importlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_payments import PROVIDER
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_published_policy_versions_remain_citable_and_unpublished_text_is_absent(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    m = importlib.import_module("ecommerce_agent.infrastructure.database.agent_aftersales")
    models = importlib.import_module("ecommerce_agent.commerce.agent_aftersales")
    policies = m.PolicyService(factory)
    now = datetime.now(UTC) - timedelta(hours=1)
    one = await policies.publish(
        MANAGER,
        models.PolicyPublication(
            policy_key="returns",
            title="公开测试政策",
            source="merchant:returns",
            text="整单退货需要人工审核。",
            effective_from=now,
        ),
    )
    result = await policies.search(EDITOR, models.PolicySearch(query="整单", policy_key="returns"))
    assert result.items[0].version == 1 and result.items[0].source == "merchant:returns"
    two = await policies.publish(
        MANAGER,
        models.PolicyPublication(
            policy_key="returns",
            title="公开测试政策",
            source="merchant:returns",
            text="已发货整单申请需要退货验收。",
            effective_from=now,
        ),
    )
    assert two.version == 2 and two.id != one.id
    assert (
        await policies.search(EDITOR, models.PolicySearch(query="验收", policy_key="returns"))
    ).items[0].id == two.id
    historical = await policies.get(EDITOR, one.id)
    assert historical.text == "整单退货需要人工审核。"
    with pytest.raises(PurchaseError):
        await policies.publish(
            EDITOR,
            models.PolicyPublication(
                policy_key="returns",
                title="拒绝",
                source="merchant:test",
                text="拒绝",
                effective_from=now,
            ),
        )


async def test_future_policy_does_not_hide_current_version_and_keyword_cannot_revive_old_policy(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    m = importlib.import_module("ecommerce_agent.infrastructure.database.agent_aftersales")
    models = importlib.import_module("ecommerce_agent.commerce.agent_aftersales")
    policies = m.PolicyService(factory)
    now = datetime.now(UTC)
    active = await policies.publish(
        MANAGER,
        models.PolicyPublication(
            policy_key="returns",
            title="当前",
            source="merchant:returns",
            text="当前政策人工审核",
            effective_from=now - timedelta(days=1),
        ),
    )
    await policies.publish(
        MANAGER,
        models.PolicyPublication(
            policy_key="returns",
            title="未来",
            source="merchant:returns",
            text="未来政策另行审核",
            effective_from=now + timedelta(days=1),
        ),
    )
    assert (await policies.search(EDITOR, models.PolicySearch(query="当前"))).items[
        0
    ].id == active.id
    await policies.publish(
        MANAGER,
        models.PolicyPublication(
            policy_key="returns",
            title="新当前",
            source="merchant:returns",
            text="新规定退货验收",
            effective_from=now - timedelta(hours=1),
        ),
    )
    assert (await policies.search(EDITOR, models.PolicySearch(query="人工审核"))).items == ()


async def test_aftersale_proposal_needs_exact_confirmation_and_commits_one_case(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    m = importlib.import_module("ecommerce_agent.infrastructure.database.agent_aftersales")
    models = importlib.import_module("ecommerce_agent.commerce.agent_aftersales")
    _, order, _ = await paid_order(factory, service)
    proposals = m.AgentAfterSaleService(factory, provider_key=PROVIDER)
    context = await proposals.context(
        MANAGER, models.AfterSaleContextInput(order_no=order.order_no)
    )
    assert context.order_id == order.order_id and context.status == "paid"
    request_id = uuid4()
    prepared = await proposals.prepare(
        MANAGER,
        models.PrepareAfterSale(order_id=order.order_id, reason="公开测试:商品不符"),
        request_id,
        uuid4(),
    )
    replay = await proposals.prepare(
        MANAGER,
        models.PrepareAfterSale(order_id=order.order_id, reason="公开测试:商品不符"),
        request_id,
        uuid4(),
    )
    assert prepared.proposal_id == replay.proposal_id and prepared.status == "pending"
    async with factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AfterSaleRow)
                .where(AfterSaleRow.order_id == order.order_id)
            )
            == 0
        )
    with pytest.raises(PurchaseError):
        await proposals.confirm(MANAGER, prepared.proposal_id, "0" * 64, 1, uuid4())
    result = await asyncio.gather(
        *(
            proposals.confirm(MANAGER, prepared.proposal_id, prepared.digest, 1, uuid4())
            for _ in range(2)
        )
    )
    assert result[0].result == result[1].result
    assert result[0].status == "confirmed" and result[0].result.result.case.status == "requested"
    assert (await proposals.get(MANAGER, prepared.proposal_id)).result == result[0].result
    async with factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AfterSaleRow)
                .where(AfterSaleRow.order_id == order.order_id)
            )
            == 1
        )
