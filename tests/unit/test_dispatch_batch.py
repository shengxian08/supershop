from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.dispatch_proposals import (
    ConfirmDispatchBatchInput,
    DispatchBatchInput,
    DispatchProposalRepository,
    DispatchProposalService,
)
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.security.actor import ActorContext


def test_batch_limits_and_duplicate_identity() -> None:
    order = uuid4()
    for ids in ([], [order, order], [uuid4() for _ in range(9)]):
        with pytest.raises(ValidationError):
            DispatchBatchInput.model_validate({"order_ids": ids, "carrier": "SF", "revision": 1})
    for revision in (0, True):
        with pytest.raises(ValidationError):
            DispatchBatchInput.model_validate(
                {"order_ids": [order], "carrier": "SF", "revision": revision}
            )
    with pytest.raises(ValidationError):
        ConfirmDispatchBatchInput.model_validate(
            {"items": [{"proposal_id": order, "digest": "a" * 64}] * 2}
        )


@pytest.mark.asyncio
async def test_confirmation_preflight_precedes_every_write_and_storage_is_unknown() -> None:
    first, second = (uuid4(), uuid4())
    events = []

    class Repo:
        async def preflight(self, who: Any, proposal_ids: Any) -> Any:
            events.append(("preflight", proposal_ids))

        async def confirm(self, who: Any, proposal_id: Any, digest: Any) -> Any:
            events.append(("confirm", proposal_id))
            raise PurchaseError(
                "PURCHASE_STORAGE_UNAVAILABLE" if proposal_id == first else "ORDER_STATE_CONFLICT"
            )

    body = ConfirmDispatchBatchInput.model_validate(
        {"items": [{"proposal_id": i, "digest": "a" * 64} for i in (first, second)]}
    )
    result = await DispatchProposalService(cast(DispatchProposalRepository, Repo())).confirm_batch(
        actor=ActorContext(tenant_id=uuid4(), customer_id=uuid4(), subject="manager"), input=body
    )
    assert events == [("preflight", (first, second)), ("confirm", first), ("confirm", second)]
    assert [i.status for i in result.items] == ["unknown", "failed"]
    assert (result.applied_count, result.failed_count, result.unknown_count) == (0, 1, 1)


@pytest.mark.asyncio
async def test_confirmation_preflight_auth_fails_closed_without_write() -> None:

    class Repo:
        async def preflight(self, who: Any, proposal_ids: Any) -> Any:
            raise PurchaseError("PURCHASE_NOT_FOUND")

        async def confirm(self, *args: Any) -> Any:
            pytest.fail("must not write before full ownership preflight")

    body = ConfirmDispatchBatchInput.model_validate(
        {"items": [{"proposal_id": uuid4(), "digest": "a" * 64}]}
    )
    with pytest.raises(PurchaseError):
        await DispatchProposalService(cast(DispatchProposalRepository, Repo())).confirm_batch(
            actor=ActorContext(tenant_id=uuid4(), customer_id=uuid4(), subject="manager"),
            input=body,
        )


@pytest.mark.asyncio
async def test_batch_tool_uses_trusted_operation_root_and_rejects_model_identity() -> None:
    from unittest.mock import AsyncMock, Mock

    from ecommerce_agent.commerce.dispatch_proposals import (
        PreparedDispatchBatch,
        PreparedDispatchItem,
    )
    from ecommerce_agent.tools.adapters.propose_order_dispatch_batch import (
        ProposeOrderDispatchBatchTool,
    )
    from ecommerce_agent.tools.contracts import ToolContext, to_json_object
    from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
    from tests.unit.test_proposal_contracts import assert_strict_objects

    order, root = uuid4(), uuid4()
    actor = ActorContext(tenant_id=uuid4(), customer_id=uuid4(), subject="manager")
    service = Mock(spec=DispatchProposalService)
    service.propose_batch = AsyncMock(
        return_value=PreparedDispatchBatch(
            items=(
                PreparedDispatchItem(
                    order_id=order,
                    status="failed",
                    proposal=None,
                    error_code="ORDER_STATE_CONFLICT",
                ),
            )
        )
    )
    tool = ProposeOrderDispatchBatchTool(service)
    assert_strict_objects(tool.definition.input_schema)
    args = to_json_object({"order_ids": [str(order)], "carrier": "SF", "revision": 1})
    context = ToolContext(actor=actor, trace_id=uuid4(), run_id=uuid4(), operation_run_id=root)
    await tool.invoke(context=context, arguments=args)
    assert service.propose_batch.await_args.kwargs["workflow_id"] == root
    for injection in ("workflow_id", "tracking_number", "_synthetic_revision"):
        with pytest.raises(ToolArgumentValidationError):
            await tool.invoke(context=context, arguments={**args, injection: str(uuid4())})
    with pytest.raises(ToolRejectedError):
        await tool.invoke(context=ToolContext(actor=actor), arguments=args)
    assert service.propose_batch.await_count == 1
