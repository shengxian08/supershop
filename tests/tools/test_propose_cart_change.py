from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ecommerce_agent.commerce.cart_proposals import (
    CartProposal,
    CartProposalInput,
    CartProposalProduct,
    CartProposalRepository,
    CartProposalService,
    CartProposalSnapshot,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.execution.projection import tool_access, tool_output
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.propose_cart_change import ProposeCartChangeTool
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolContext,
    ToolSuccess,
    to_json_object,
)
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
from tests.unit.test_proposal_contracts import assert_strict_objects


@pytest.mark.asyncio
async def test_strict_context_replay_and_display_without_authorizing_a_write() -> None:
    actor = ActorContext(uuid4(), uuid4(), "customer")
    context = ToolContext(actor=actor, trace_id=uuid4(), run_id=uuid4())
    body, now = CartProposalInput(product_id=uuid4(), quantity=3), datetime.now(UTC)
    proposal = CartProposal(
        proposal_id=uuid4(), client_request_id=uuid4(), digest="a" * 64, input=body,
        snapshot=CartProposalSnapshot(
            product=CartProposalProduct(product_id=body.product_id, sku="SKU", name="商品",
                                        unit_price_minor=100, currency="CNY", purchasable=True),
            cart_version=0, before_quantity=0, available_quantity=5,
        ), status="pending", created_at=now, expires_at=now + timedelta(minutes=15),
        finished_at=None, result=None,
    )
    repo = Mock(spec=CartProposalRepository)
    repo.propose = AsyncMock(return_value=proposal)
    tool = ProposeCartChangeTool(CartProposalService(repo))
    assert_strict_objects(tool.definition.input_schema)
    arguments = to_json_object(body.model_dump(mode="json"))
    output = await tool.invoke(context=context, arguments=arguments)
    await tool.invoke(context=context, arguments=dict(reversed(list(arguments.items()))))
    calls = repo.propose.await_args_list
    assert calls[0] == calls[1]
    assert calls[0].args[0] == scope(actor) and calls[0].args[2] == context.trace_id
    assert calls[0].kwargs == {"source_run_id": context.run_id}
    assert set(output.model_dump()) == {
        "proposal_id", "status", "product_id", "quantity", "expires_at",
        "requires_explicit_confirmation",
    }
    assert output.requires_explicit_confirmation and tool_access(tool.definition.name) == "customer"
    request = ToolCallRequest(tool_call_id="call", name=tool.definition.name, arguments=arguments)
    display = tool_output(request, ToolSuccess(
        tool_call_id="call", tool_name=tool.definition.name, output=output.model_dump(mode="json"),
    ))
    assert display.proposal and display.proposal.kind == "cart"
    assert display.proposal.proposal_id == proposal.proposal_id
    assert any(field.key == "quantity" and field.value == 3 for field in display.input)
    assert "digest" not in display.model_dump_json()
    for invalid in [
        {**arguments, "quantity": True}, {**arguments, "quantity": "3"},
        {**arguments, "quantity": -1}, {**arguments, "quantity": 100},
        {**arguments, "customer_id": str(uuid4())}, {**arguments, "subject": "merchant"},
        {**arguments, "tenant_id": str(uuid4())}, {**arguments, "digest": "b" * 64},
        {**arguments, "source_run_id": str(uuid4())}, {},
    ]:
        with pytest.raises(ToolArgumentValidationError):
            await tool.invoke(context=context, arguments=to_json_object(invalid))
    for missing in [ToolContext(actor=actor), ToolContext(actor=actor, run_id=uuid4())]:
        with pytest.raises(ToolRejectedError):
            await tool.invoke(context=missing, arguments=arguments)
    with pytest.raises(ToolRejectedError) as missing_subject:
        await tool.invoke(context=ToolContext(
            actor=ActorContext(actor.tenant_id, actor.customer_id, None),
            run_id=context.run_id, trace_id=context.trace_id,
        ), arguments=arguments)
    assert missing_subject.value.code == "PURCHASE_FORBIDDEN" and repo.propose.await_count == 2
    repo.propose.side_effect = PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
    with pytest.raises(ToolRejectedError) as storage:
        await tool.invoke(context=context, arguments=arguments)
    assert storage.value.code == "PURCHASE_STORAGE_UNAVAILABLE"
    repo.confirm.assert_not_called()
