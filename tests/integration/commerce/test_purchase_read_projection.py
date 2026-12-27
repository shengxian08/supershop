# ruff: noqa: RUF001 -- localized request fixtures.

from datetime import timedelta

import pytest
from sqlalchemy import func, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.agent.models.interaction import UiEntity, WorkflowStep
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
from ecommerce_agent.infrastructure.database.models import AgentRunRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    PurchaseReceiptRow,
)
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_workflow_business_projection import saved_plan
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize(
    "variant", ["simple", "mixed", "order_context", "wrong_subject", "wrong_family", "explicit"]
)
async def test_receipt_bound_order_read_is_owner_scoped_and_never_expires_or_mutates_order(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    variant: str,
) -> None:
    _, order, _ = await paid_order(factory, service)
    target = UiEntity(kind="order", id=order.order_id)
    plan = await saved_plan(
        factory,
        steps=(
            WorkflowStep(
                id="buy", kind="cart_change", title="Buy", operation="purchase", target=target
            ),
            WorkflowStep(
                id="lookup",
                kind="order_lookup",
                title="Order",
                target=target if variant == "explicit" else None,
            ),
        ),
    )
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == plan.id)
            .values(
                durable_message="购买 HEADPHONE 1 件"
                if variant != "mixed"
                else "购买 HEADPHONE 1 件，查看订单 DEMO-10086",
                ui_context={
                    "version": 1,
                    "page": "agent",
                    "selection": [{"kind": "order", "id": str(order.order_id)}],
                }
                if variant == "order_context"
                else None,
            )
        )
        if variant != "wrong_family":
            await session.execute(
                update(PurchaseReceiptRow)
                .where(
                    PurchaseReceiptRow.tenant_id == MANAGER.tenant_id,
                    PurchaseReceiptRow.customer_id == MANAGER.customer_id,
                    PurchaseReceiptRow.kind == "checkout",
                )
                .values(
                    request_id=plan.id,
                    actor_subject="someone_else" if variant == "wrong_subject" else MANAGER.subject,
                )
            )
        # A workflow GET must not run the purchasing expiry/release path.
        await session.execute(
            update(CheckoutRow)
            .where(CheckoutRow.order_id == order.order_id)
            .values(expires_at=func.clock_timestamp() - timedelta(days=1))
        )
        await session.execute(
            update(PaymentRow)
            .where(PaymentRow.order_id == order.order_id)
            .values(state="processing")
        )

    async def snapshot() -> dict[str, object]:
        async with factory() as session:
            return {
                table: await session.scalar(
                    text(f"SELECT jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text) FROM {table} t")
                )
                for table in (
                    "orders",
                    "order_checkouts",
                    "purchase_receipts",
                    "payments",
                    "agent_runs",
                    "inventory_events",
                )
            }

    before = await snapshot()
    repo = PostgresWorkflowRepository(factory)
    result = await repo.get(MANAGER, plan.id)
    listed = next(item for item in (await repo.list(MANAGER)).items if item.id == plan.id)
    assert result == listed
    assert result.steps[1].status == (
        "completed" if variant in {"simple", "explicit"} else "pending"
    )
    assert result.steps[0].status != "completed"
    if result.steps[1].status == "completed":
        assert result.steps[1].action is not None
        assert result.steps[1].action.entity_id == order.order_id
    assert "HEADPHONE" not in result.model_dump_json()
    assert await snapshot() == before


async def test_latest_mixed_continuation_does_not_inherit_purchase_only_binding(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    steps = (
        WorkflowStep(
            id="buy",
            kind="cart_change",
            title="Buy",
            operation="purchase",
            target=UiEntity(kind="order", id=order.order_id),
        ),
        WorkflowStep(id="lookup", kind="order_lookup", title="Order"),
    )
    plan = await saved_plan(factory, steps=steps)
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == plan.id)
            .values(durable_message="购买 HEADPHONE 1 件")
        )
        await session.execute(
            update(PurchaseReceiptRow)
            .where(PurchaseReceiptRow.kind == "checkout")
            .values(request_id=plan.id)
        )
    await saved_plan(factory, root=plan.id, steps=steps)
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id != plan.id)
            .values(durable_message="查看订单 DEMO-10086")
        )
    result = await PostgresWorkflowRepository(factory).get(MANAGER, plan.id)
    assert result.steps[0].status == "completed"
    assert result.steps[1].status == "pending" and result.steps[1].target is None
