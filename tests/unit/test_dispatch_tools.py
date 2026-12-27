from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ecommerce_agent.commerce.dispatch_proposals import (
    DispatchProposal,
    DispatchProposalInput,
    DispatchProposalOrder,
    DispatchProposalService,
)
from ecommerce_agent.commerce.fulfillment import FulfillmentService, MerchantOrderPage
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.list_managed_orders import ListManagedOrdersTool
from ecommerce_agent.tools.adapters.propose_order_dispatch import ProposeOrderDispatchTool
from ecommerce_agent.tools.contracts import ToolContext, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
from tests.unit.test_proposal_contracts import assert_strict_objects


def test_merchant_tools_have_finite_observable_names() -> None:
    from ecommerce_agent.observability.telemetry import SpanMetadata, safe_span_attributes

    for name in ["list_managed_orders", "propose_order_dispatch", "list_managed_products",
                 "get_managed_product", "propose_catalog_change", "propose_image_task"]:
        assert safe_span_attributes(SpanMetadata(tool_name=name))["tool_name"] == name


@pytest.mark.asyncio
async def test_dispatch_tool_replay_key_context_and_minimal_output() -> None:
    actor = ActorContext(tenant_id=uuid4(), customer_id=uuid4(), subject="merchant")
    context = ToolContext(actor=actor, trace_id=uuid4(), run_id=uuid4())
    body = DispatchProposalInput(order_id=uuid4(), carrier="顺丰", tracking_number="SF123")
    now = datetime.now(UTC)
    service = Mock(spec=DispatchProposalService)
    service.propose = AsyncMock(
        return_value=DispatchProposal(
            proposal_id=uuid4(),
            client_request_id=uuid4(),
            digest="a" * 64,
            input=body,
            order=DispatchProposalOrder(
                order_id=body.order_id,
                order_no="ORDER1",
                status="paid",
                currency="CNY",
                total_amount_minor=100,
                items=(),
                created_at=now,
            ),
            status="pending",
            created_at=now,
            expires_at=now + timedelta(minutes=15),
            finished_at=None,
            result=None,
        )
    )
    tool = ProposeOrderDispatchTool(service)
    assert_strict_objects(tool.definition.input_schema)
    args = to_json_object(body.model_dump(mode="json"))
    output = await tool.invoke(context=context, arguments=args)
    await tool.invoke(context=context, arguments={**args, "carrier": " 顺丰 "})
    calls = service.propose.await_args_list
    assert calls[0].kwargs["client_request_id"] == calls[1].kwargs["client_request_id"]
    assert calls[0].kwargs["actor"] == actor
    assert calls[0].kwargs["trace_id"] == context.trace_id
    assert set(output.model_dump()) == {
        "proposal_id",
        "status",
        "order_no",
        "expires_at",
        "requires_explicit_confirmation",
    }
    assert output.requires_explicit_confirmation
    for missing in [ToolContext(actor=actor), ToolContext(actor=actor, run_id=uuid4())]:
        with pytest.raises(ToolRejectedError):
            await tool.invoke(context=missing, arguments=args)
    with pytest.raises(ToolArgumentValidationError):
        await tool.invoke(context=context, arguments={**args, "digest": "a" * 64})
    assert service.propose.await_count == 2
    service.propose.side_effect = PurchaseError("PURCHASE_FORBIDDEN")
    with pytest.raises(ToolRejectedError):
        await tool.invoke(context=context, arguments=args)


@pytest.mark.asyncio
async def test_managed_orders_tool_has_strict_cursor_and_trusted_scope() -> None:
    actor = ActorContext(tenant_id=uuid4(), customer_id=uuid4(), subject="merchant")
    repository = Mock()
    repository.orders = AsyncMock(
        return_value=MerchantOrderPage(
            items=(),
            has_more=False,
            next_cursor=None,
        )
    )
    tool = ListManagedOrdersTool(FulfillmentService(repository))
    assert_strict_objects(tool.definition.input_schema)
    context = ToolContext(actor=actor)
    result = await tool.invoke(context=context, arguments={"cursor": None})
    assert not result.items
    assert repository.orders.await_args.args[0].subject == actor.subject
    for arguments in [{}, {"cursor": "invalid"}, {"cursor": None, "tenant_id": str(uuid4())}]:
        with pytest.raises(ToolArgumentValidationError):
            await tool.invoke(context=context, arguments=to_json_object(arguments))
    repository.orders.side_effect = PurchaseError("PURCHASE_FORBIDDEN")
    with pytest.raises(ToolRejectedError):
        await tool.invoke(context=context, arguments={"cursor": None})
