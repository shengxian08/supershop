from typing import cast
from uuid import UUID, uuid4

import pytest

from ecommerce_agent.commerce.purchasing import (
    CartLine,
    CartView,
    PurchaseError,
    PurchaseScope,
    PurchasingRepository,
    PurchasingService,
)
from ecommerce_agent.execution.projection import safe_tool, tool_access, tool_output
from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_cart import GetCartTool
from ecommerce_agent.tools.contracts import JsonValue, ToolCallRequest, ToolContext, ToolSuccess
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class CartRepository:
    def __init__(self, count: int = 12) -> None:
        self.calls: list[PurchaseScope] = []
        self.error: PurchaseError | None = None
        self.value = CartView(
            version=3,
            items=tuple(CartLine(
                product_id=UUID(int=i + 1), sku=f"SKU-{i}", name=f"商品{i}", quantity=2,
                unit_price_minor=1250, currency="CNY", line_total_minor=2500,
                available_quantity=1, purchasable=i != 0,
            ) for i in range(count)),
            currency="CNY" if count else None, total_amount_minor=count * 2500,
            quote_digest="a" * 64,
        )

    async def cart(self, who: PurchaseScope) -> CartView:
        self.calls.append(who)
        if self.error:
            raise self.error
        return self.value


def tool(repo: CartRepository) -> GetCartTool:
    return GetCartTool(PurchasingService(cast(PurchasingRepository, repo)))


def context(subject: str | None = "customer") -> ToolContext:
    return ToolContext(actor=ActorContext(uuid4(), uuid4(), subject))


@pytest.mark.asyncio
async def test_real_scope_paging_and_allowlisted_snapshot() -> None:
    repo, ctx = CartRepository(), context()
    output = await tool(repo).invoke(context=ctx, arguments={"offset": 0, "limit": 10})
    assert repo.calls == [PurchaseScope(ctx.actor.tenant_id, ctx.actor.customer_id, "customer")]
    assert output.item_count == 12 and len(output.items) == 10
    assert output.total_amount_minor == 30000 and output.cart_version == 3
    assert output.next_offset == 10 and output.has_more
    assert "quote_digest" not in output.model_dump() and "customer_id" not in output.model_dump()
    request = ToolCallRequest(tool_call_id="private-call", name="get_cart",
                              arguments={"offset": 0, "limit": 10})
    result = ToolSuccess(tool_call_id="private-call", tool_name="get_cart",
                         output=output.model_dump(mode="json"))
    presentation = project_results((result,))
    assert presentation is not None and presentation.blocks[0].kind == "cart"
    assert tool_output(request, result).presentation == presentation
    assert safe_tool("get_cart") == "get_cart" and tool_access("get_cart") == "customer"
    assert "private-call" not in presentation.model_dump_json()
    last = await tool(repo).invoke(context=ctx, arguments={"offset": 10, "limit": 10})
    assert len(last.items) == 2 and not last.has_more and last.next_offset is None
    assert last.items[0].product_id == UUID(int=11)


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [
    {}, {"offset": -1, "limit": 10}, {"offset": 51, "limit": 10},
    {"offset": 0, "limit": 11}, {"offset": 0, "limit": 0},
    {"offset": True, "limit": 10}, {"offset": "0", "limit": 10},
    {"offset": 0, "limit": 10, "customer_id": "injected"},
    {"offset": 0, "limit": 10, "subject": "injected"},
])
async def test_invalid_or_identity_arguments_never_reach_repository(
    arguments: dict[str, JsonValue],
) -> None:
    repo = CartRepository()
    with pytest.raises(ToolArgumentValidationError):
        await tool(repo).invoke(context=context(), arguments=arguments)
    assert not repo.calls


@pytest.mark.asyncio
async def test_empty_cart_and_out_of_range_page_remain_read_only() -> None:
    repo = CartRepository(0)
    result = await tool(repo).invoke(context=context(), arguments={"offset": 50, "limit": 10})
    assert not result.items and result.item_count == 0
    assert result.currency is None and result.total_amount_minor == 0
    assert not result.has_more and result.next_offset is None


@pytest.mark.asyncio
async def test_missing_subject_and_storage_failure_are_finite() -> None:
    repo = CartRepository()
    with pytest.raises(ToolRejectedError) as missing:
        await tool(repo).invoke(context=context(None), arguments={"offset": 0, "limit": 10})
    assert missing.value.code == "PURCHASE_FORBIDDEN" and not repo.calls
    repo.error = PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
    with pytest.raises(ToolRejectedError) as storage:
        await tool(repo).invoke(context=context(), arguments={"offset": 0, "limit": 10})
    assert storage.value.code == "PURCHASE_STORAGE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_mixed_currency_and_maximum_unicode_page_fit_step_budget() -> None:
    from ecommerce_agent.execution.models import MAX_DISPLAY_BYTES

    repo = CartRepository(10)
    repo.value = repo.value.model_copy(update={
        "items": tuple(item.model_copy(update={
            "name": "𠀀" * 200, "sku": "𠀀" * 64,
            "currency": "USD" if index else "CNY",
        }) for index, item in enumerate(repo.value.items)),
        "currency": None, "total_amount_minor": None,
    })
    output = await tool(repo).invoke(context=context(), arguments={"offset": 0, "limit": 10})
    assert output.currency is None and output.total_amount_minor is None
    result = ToolSuccess(tool_call_id="call", tool_name="get_cart",
                         output=output.model_dump(mode="json"))
    request = ToolCallRequest(tool_call_id="call", name="get_cart",
                              arguments={"offset": 0, "limit": 10})
    display = tool_output(request, result)
    assert display.presentation is not None and not display.truncated
    assert len(display.model_dump_json().encode("utf-8")) <= MAX_DISPLAY_BYTES


@pytest.mark.asyncio
@pytest.mark.parametrize("count, offset", [(0, 0), (1, 0), (12, 10), (12, 11)])
async def test_cart_replaces_old_product_reference_and_partial_page_is_not_implicit(
    count: int, offset: int,
) -> None:
    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.sessions.reference_projection import project_references

    output = await tool(CartRepository(count)).invoke(
        context=context(), arguments={"offset": offset, "limit": 1},
    )
    if offset == 11:
        assert not output.has_more and output.next_offset is None
    presentation = project_results((ToolSuccess(
        tool_call_id="call", tool_name="get_cart", output=output.model_dump(mode="json"),
    ),))
    references = project_references(SessionReferences(product_ids=(UUID(int=99),)), presentation)
    assert references.product_ids == tuple(item.product_id for item in output.items)
    assert references.products_truncated is (count > len(output.items))
