from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.fulfillment import DispatchInput
from ecommerce_agent.commerce.purchasing import CartChange, CheckoutInput, PurchaseError, scope
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.fulfillment_models import FulfillmentActionRow
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_purchasing import address
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_exact_managed_order_lookup_returns_safe_facts_instead_of_first_page_row(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    purchases, first, product_id = await paid_order(factory, service)
    cart = await purchases.cart(scope(MANAGER))
    cart = await purchases.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(),
            expected_version=cart.version,
            product_id=product_id,
            quantity=1,
        ),
        uuid4(),
    )
    second = await purchases.checkout(
        scope(MANAGER),
        CheckoutInput(
            client_request_id=uuid4(),
            cart_version=cart.version,
            quote_digest=cart.quote_digest,
            shipping=address(),
        ),
        uuid4(),
    )
    repo = PostgresFulfillmentRepository(factory)
    await repo.dispatch(
        scope(MANAGER),
        first.order_id,
        DispatchInput(
            client_request_id=uuid4(),
            carrier="Express",
            tracking_number="TRACK123",
        ),
        uuid4(),
    )
    async with factory() as session:
        count = await session.scalar(select(func.count()).select_from(FulfillmentActionRow))
    lookup = await repo.lookup(scope(MANAGER), order_no=second.order_no)
    assert lookup.order_id == second.order_id and lookup.status == "pending_payment"
    assert lookup.items[0].product_id == product_id
    shipped = await repo.lookup(scope(MANAGER), order_id=first.order_id)
    assert shipped.status == "shipped" and shipped.shipment is not None
    assert shipped.shipment.carrier == "Express" and shipped.shipment.tracking_number == "TRACK123"
    encoded = shipped.model_dump_json()
    for sensitive in (
        "shipping",
        "phone",
        "recipient",
        "address_line",
        "customer_id",
        "actor_subject",
        "transaction_id",
        "fulfill-transaction",
        "13800000000",
    ):
        assert sensitive not in encoded
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(FulfillmentActionRow)) == count
    with pytest.raises(PurchaseError) as missing:
        await repo.lookup(scope(MANAGER), order_no="MISSING-EXACT")
    assert missing.value.code == "PURCHASE_NOT_FOUND"


async def test_managed_order_lookup_rechecks_exact_manager_tenant_subject_and_revocation(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresFulfillmentRepository(factory)
    for actor, code in (
        (FOREIGN, "PURCHASE_NOT_FOUND"),
        (EDITOR, "PURCHASE_FORBIDDEN"),
        (replace(MANAGER, subject="another"), "PURCHASE_FORBIDDEN"),
    ):
        for by_number in (False, True):
            with pytest.raises(PurchaseError) as denied:
                await repo.lookup(
                    scope(actor),
                    order_id=None if by_number else order.order_id,
                    order_no=order.order_no if by_number else None,
                )
            assert denied.value.code == code
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
            )
            .values(is_active=False)
        )
    with pytest.raises(PurchaseError) as revoked:
        await repo.lookup(scope(MANAGER), order_id=order.order_id)
    assert revoked.value.code == "PURCHASE_FORBIDDEN"


async def test_managed_order_is_registered_as_a_read_only_exact_lookup(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from unittest.mock import Mock

    from ecommerce_agent.agent.models.contracts import ModelAnswer
    from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
    from ecommerce_agent.agent.runtime.contracts import AgentRuntimeOptions
    from ecommerce_agent.api.dependencies import StaticActorResolver
    from ecommerce_agent.bootstrap import _compose_api_dependencies
    from ecommerce_agent.core.readiness import ReadinessProbe
    from ecommerce_agent.tools.executor import ToolExecutorOptions

    deps = _compose_api_dependencies(
        engine=factory.kw["bind"],
        model_provider=ScriptedModelProvider((ModelAnswer(content="Read only"),)),
        actor_resolver=StaticActorResolver(MANAGER),
        runtime_options=AgentRuntimeOptions(4, 2, 20, 5, 4096),
        tool_options=ToolExecutorOptions(5, 16384),
        readiness_probe=Mock(spec=ReadinessProbe),
        enable_catalog_proposals=True,
    )
    assert deps.task_executor is not None
    definition = next(
        (item for item in deps.task_executor.definitions() if item.name == "get_managed_order"),
        None,
    )
    assert definition is not None and definition.read_only


@pytest.mark.parametrize("downgrade", ["editor", "revoked"])
async def test_managed_order_tasks_and_history_remain_manager_only_in_compound_mode(
    factory: async_sessionmaker[AsyncSession],
    downgrade: str,
) -> None:
    from ecommerce_agent.agent.models.interaction import WorkflowStep
    from ecommerce_agent.commerce.agent_workflows import WorkflowError
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from ecommerce_agent.infrastructure.database.models import AgentRunRow
    from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
    from ecommerce_agent.sessions.models import SessionOwner
    from tests.integration.commerce.test_workflow_business_projection import saved_plan

    private = tuple(
        [
            await saved_plan(
                factory,
                mode="aftersales",
                title="Private merchant task",
                steps=(
                    WorkflowStep(
                        id="order",
                        kind="order_lookup",
                        title="Merchant facts",
                        operation="managed_order",
                        status="completed",
                    ),
                ),
            )
            for _ in range(21)
        ]
    )
    customer = await saved_plan(factory)
    async with factory.begin() as session:
        record = await session.scalar(select(AgentRunRow).where(AgentRunRow.id == private[0].id))
        assert record is not None
        session_id, request_id = record.session_id, record.client_request_id
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
            )
            .values(
                is_active=downgrade != "revoked",
                role="catalog_editor" if downgrade == "editor" else "catalog_manager",
            )
        )
    reader = PostgresWorkflowRepository(factory)
    page = await reader.list(MANAGER)
    assert [plan.id for plan in page.items] == [customer.id]
    assert not page.has_more and page.next_cursor is None
    with pytest.raises(WorkflowError) as denied:
        await reader.get(MANAGER, private[0].id)
    assert denied.value.code == "WORKFLOW_ACCESS_DENIED"
    who = SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "")
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    assert (await store.get_request(who, request_id)).workflow is None
    assert "不应公开的运行文本" not in str((await store.get_session(who, session_id)).history)
    assert "不应公开的运行文本" not in str((await store.list_turns(who, session_id)).turns)
