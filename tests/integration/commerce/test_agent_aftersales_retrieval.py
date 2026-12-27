from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.agent_aftersales import (
    AfterSaleContextInput,
    PolicyPublication,
    PolicySearch,
)
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow
from ecommerce_agent.infrastructure.database.agent_aftersales import (
    AgentAfterSaleService,
    PolicyService,
)
from ecommerce_agent.infrastructure.database.agent_task_models import AgentAfterSaleProposalRow
from ecommerce_agent.tools.adapters.prepare_aftersales import PrepareAfterSaleTool
from ecommerce_agent.tools.contracts import ToolContext, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("query", ["returns", "退款合成规则", "整单申请", "%", "_"])
async def test_policy_query_matches_literal_key_title_or_text_in_the_current_tenant(
    factory: async_sessionmaker[AsyncSession],
    query: str,
) -> None:
    policies = PolicyService(factory)
    publication = PolicyPublication(
        policy_key="returns_2026",
        title="退款合成规则 100%审核",
        source="synthetic demo policy",
        text="整单申请需要人工审核。",
        effective_from=datetime.now(UTC) - timedelta(hours=1),
    )
    owned = await policies.publish(MANAGER, publication)
    await policies.publish(FOREIGN, publication)
    result = await policies.search(EDITOR, PolicySearch(query=query))
    assert [item.id for item in result.items] == [owned.id]
    assert result.items[0].source == "synthetic demo policy"
    assert result.items[0].version == 1
    for wildcard in ("returns%", "returns_2027"):
        assert (await policies.search(EDITOR, PolicySearch(query=wildcard))).items == ()


async def test_key_and_title_matches_cannot_revive_old_or_future_policy_versions(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    policies = PolicyService(factory)
    now = datetime.now(UTC)
    base = PolicyPublication(
        policy_key="returns",
        title="旧版合成规则",
        source="synthetic demo policy",
        text="旧版整单申请",
        effective_from=now - timedelta(days=2),
    )
    await policies.publish(MANAGER, base)
    current = await policies.publish(
        MANAGER,
        base.model_copy(
            update={
                "title": "当前合成规则",
                "text": "当前整单申请",
                "effective_from": now - timedelta(days=1),
            }
        ),
    )
    await policies.publish(
        MANAGER,
        base.model_copy(
            update={
                "title": "未来合成规则",
                "text": "未来整单申请",
                "effective_from": now + timedelta(days=1),
            }
        ),
    )
    result = await policies.search(EDITOR, PolicySearch(query="returns"))
    assert [item.id for item in result.items] == [current.id]
    assert (await policies.search(EDITOR, PolicySearch(query="当前合成规则"))).items[
        0
    ].id == current.id
    assert (await policies.search(EDITOR, PolicySearch(query="旧版合成规则"))).items == ()
    assert (await policies.search(EDITOR, PolicySearch(query="未来合成规则"))).items == ()


async def test_empty_policy_lookup_can_prepare_only_an_owned_pending_review_proposal(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    cases = AgentAfterSaleService(factory)
    context = await cases.context(MANAGER, AfterSaleContextInput(order_id=order.order_id))
    assert context.order_id == order.order_id and context.status == "paid"
    policies = await PolicyService(factory).search(MANAGER, PolicySearch(query="returns"))
    assert policies.items == ()
    proposal = await PrepareAfterSaleTool(cases).invoke(
        context=ToolContext(actor=MANAGER, trace_id=uuid4()),
        arguments=to_json_object(
            {
                "order_id": str(context.order_id),
                "reason": "商品损坏",
                "policy_ids": [],
            }
        ),
    )
    assert proposal.input.policy_ids == ()
    assert proposal.snapshot.historical_policy_applicability == "requires_review"
    assert proposal.status == "pending" and proposal.requires_explicit_confirmation
    assert proposal.result is None
    async with factory() as session:
        assert (
            await session.scalar(select(func.count()).select_from(AgentAfterSaleProposalRow)) == 1
        )
        assert await session.scalar(select(func.count()).select_from(AfterSaleRow)) == 0
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "paid"


async def test_missing_reason_and_other_customer_order_cannot_prepare_an_application(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    cases = AgentAfterSaleService(factory)
    context = await cases.context(MANAGER, AfterSaleContextInput(order_no=order.order_no))
    assert context.order_id == order.order_id
    tool = PrepareAfterSaleTool(cases)
    with pytest.raises(ToolArgumentValidationError):
        await tool.invoke(
            context=ToolContext(actor=MANAGER, trace_id=uuid4()),
            arguments=to_json_object({"order_id": str(order.order_id), "policy_ids": []}),
        )
    with pytest.raises(PurchaseError) as denied:
        await cases.context(EDITOR, AfterSaleContextInput(order_id=order.order_id))
    assert denied.value.code == "PURCHASE_NOT_FOUND"
    async with factory() as session:
        assert (
            await session.scalar(select(func.count()).select_from(AgentAfterSaleProposalRow)) == 0
        )
        assert await session.scalar(select(func.count()).select_from(AfterSaleRow)) == 0
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "paid"
