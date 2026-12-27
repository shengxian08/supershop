from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ecommerce_agent.commerce.refund_reviews import (
    ManagedRefund,
    ManagedRefundDetail,
    RefundReviewRepository,
)
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolContext, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


def detail() -> ManagedRefundDetail:
    return ManagedRefundDetail(
        refund=ManagedRefund(
            refund_id=uuid4(),
            case_id=uuid4(),
            order_id=uuid4(),
            order_no="ORDER-1",
            state="review",
            case_status="review",
            order_status="refund_pending",
            amount_minor=1200,
            currency="CNY",
            submitted=True,
            provider_matches=True,
            failure_code="REFUND_REVIEW_REQUIRED",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            recheck_pending=False,
            next_recheck_at=None,
            notification_pending=0,
            notification_failed=0,
            last_notification_at=None,
            needs_attention=True,
        ),
        rechecks=(),
        rechecks_has_more=False,
        notifications=(),
        notifications_has_more=False,
    )


@pytest.mark.asyncio
async def test_tool_returns_only_safe_facts_and_links_existing_case_for_manual_recovery() -> None:
    from ecommerce_agent.commerce.refund_reviews import ManagedRefundLookupService
    from ecommerce_agent.tools.adapters.get_managed_refund import GetManagedRefundTool

    repo = Mock(spec=RefundReviewRepository)
    value = detail()
    repo.get = AsyncMock(return_value=value)
    service = ManagedRefundLookupService(repo)
    service.configure_provider("configured-provider")
    tool = GetManagedRefundTool(service)
    actor = ActorContext(uuid4(), uuid4(), "manager")
    result = await tool.invoke(
        context=ToolContext(actor),
        arguments=to_json_object(
            {
                "refund_id": str(value.refund.refund_id),
                "order_no": None,
            }
        ),
    )
    assert tool.definition.name == "get_managed_refund" and tool.definition.read_only
    assert result.case_id == value.refund.case_id and result.amount_minor == 1200
    assert result.state == "review" and result.submitted and result.recovery_available
    assert result.requires_confirmation
    assert set(result.model_dump()) == {
        "refund_id",
        "case_id",
        "order_no",
        "amount_minor",
        "currency",
        "state",
        "case_status",
        "order_status",
        "submitted",
        "recovery_available",
        "requires_confirmation",
    }
    assert "transaction_id" not in result.model_dump_json()
    repo.get.assert_awaited_once()
    who, refund_id, provider_key = repo.get.await_args.args
    assert (who.tenant_id, who.customer_id, who.subject, refund_id, provider_key) == (
        actor.tenant_id,
        actor.customer_id,
        actor.subject,
        value.refund.refund_id,
        "configured-provider",
    )


@pytest.mark.asyncio
async def test_tool_uses_order_number_lookup_without_listing_unrelated_refunds() -> None:
    from ecommerce_agent.commerce.refund_reviews import ManagedRefundLookupService
    from ecommerce_agent.tools.adapters.get_managed_refund import GetManagedRefundTool

    repo = Mock(spec=RefundReviewRepository)
    repo.get_by_order_no = AsyncMock(return_value=detail())
    tool = GetManagedRefundTool(ManagedRefundLookupService(repo))
    actor = ActorContext(uuid4(), uuid4(), "manager")
    result = await tool.invoke(
        context=ToolContext(actor),
        arguments=to_json_object(
            {
                "refund_id": None,
                "order_no": "ORDER-1",
            }
        ),
    )
    assert result.order_no == "ORDER-1"
    repo.list.assert_not_called()
    repo.get_by_order_no.assert_awaited_once()


@pytest.mark.asyncio
async def test_tool_rejects_ambiguous_identity_and_maps_permission_errors_safely() -> None:
    from ecommerce_agent.commerce.purchasing import PurchaseError
    from ecommerce_agent.commerce.refund_reviews import ManagedRefundLookupService
    from ecommerce_agent.tools.adapters.get_managed_refund import GetManagedRefundTool

    repo = Mock(spec=RefundReviewRepository)
    repo.get = AsyncMock(side_effect=PurchaseError("PURCHASE_FORBIDDEN"))
    tool = GetManagedRefundTool(ManagedRefundLookupService(repo))
    actor = ActorContext(uuid4(), uuid4(), "manager")
    for arguments in (
        {"refund_id": None, "order_no": None},
        {"refund_id": str(uuid4()), "order_no": "ORDER-1"},
        {"refund_id": str(uuid4()), "order_no": None, "tenant_id": str(uuid4())},
    ):
        with pytest.raises(ToolArgumentValidationError):
            await tool.invoke(context=ToolContext(actor), arguments=to_json_object(arguments))
    with pytest.raises(ToolRejectedError) as error:
        await tool.invoke(
            context=ToolContext(actor),
            arguments=to_json_object(
                {
                    "refund_id": str(uuid4()),
                    "order_no": None,
                }
            ),
        )
    assert error.value.code == "PURCHASE_FORBIDDEN"
