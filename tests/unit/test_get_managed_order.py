from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ecommerce_agent.commerce.fulfillment import FulfillmentRepository, FulfillmentService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolContext, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


@pytest.mark.asyncio
@pytest.mark.parametrize("by_number", [False, True])
async def test_managed_order_reads_exact_identity_with_missing_nullable_counterpart(
    by_number: bool,
) -> None:
    from ecommerce_agent.commerce.fulfillment import ManagedOrderFacts
    from ecommerce_agent.tools.adapters.get_managed_order import GetManagedOrderTool

    identity = uuid4()
    value = ManagedOrderFacts(
        order_id=identity,
        order_no="ORDER-2",
        status="paid",
        currency="CNY",
        total_amount_minor=19900,
        items=(),
        items_has_more=False,
        shipment=None,
    )
    repo = Mock(spec=FulfillmentRepository)
    repo.lookup = AsyncMock(return_value=value)
    tool = GetManagedOrderTool(FulfillmentService(repo))
    actor = ActorContext(uuid4(), uuid4(), "current-manager")
    arguments = {"order_no": "ORDER-2"} if by_number else {"order_id": str(identity)}
    result = await tool.invoke(context=ToolContext(actor), arguments=to_json_object(arguments))
    assert result == value and tool.definition.name == "get_managed_order"
    assert tool.definition.read_only
    assert set(result.model_dump()) == {
        "order_id",
        "order_no",
        "status",
        "currency",
        "total_amount_minor",
        "items",
        "items_has_more",
        "shipment",
    }
    repo.orders.assert_not_called()
    repo.dispatch.assert_not_called()
    args, kwargs = repo.lookup.await_args
    who = args[0]
    assert (who.tenant_id, who.customer_id, who.subject) == (
        actor.tenant_id,
        actor.customer_id,
        actor.subject,
    )
    assert kwargs == {
        "order_id": None if by_number else identity,
        "order_no": "ORDER-2" if by_number else None,
    }


@pytest.mark.asyncio
async def test_managed_order_rejects_ambiguous_or_injected_identity_and_maps_revocation() -> None:
    from ecommerce_agent.commerce.purchasing import PurchaseError
    from ecommerce_agent.tools.adapters.get_managed_order import GetManagedOrderTool

    repo = Mock(spec=FulfillmentRepository)
    repo.lookup = AsyncMock(side_effect=PurchaseError("PURCHASE_FORBIDDEN"))
    tool = GetManagedOrderTool(FulfillmentService(repo))
    context = ToolContext(ActorContext(uuid4(), uuid4(), "manager"))
    for arguments in (
        {},
        {"order_id": None, "order_no": None},
        {"order_id": str(uuid4()), "order_no": "ORDER-1"},
        {"order_no": "ORDER-1", "tenant_id": str(uuid4())},
    ):
        with pytest.raises(ToolArgumentValidationError):
            await tool.invoke(context=context, arguments=to_json_object(arguments))
    with pytest.raises(ToolRejectedError) as denied:
        await tool.invoke(context=context, arguments={"order_no": "ORDER-1"})
    assert denied.value.code == "PURCHASE_FORBIDDEN"


def test_managed_order_marker_is_manager_only_even_in_an_aftersales_task() -> None:
    from ecommerce_agent.agent.models.interaction import WorkflowPlan, WorkflowStep
    from ecommerce_agent.commerce.agent_workflows import merchant_access_allowed

    plan = WorkflowPlan(
        id=uuid4(),
        title="查询订单",
        task_mode="aftersales",
        steps=(
            WorkflowStep(
                id="order", kind="order_lookup", title="商家订单", operation="managed_order"
            ),
        ),
    )
    assert not merchant_access_allowed(plan, None)
    assert not merchant_access_allowed(plan, "catalog_editor")
    assert merchant_access_allowed(plan, "catalog_manager")
