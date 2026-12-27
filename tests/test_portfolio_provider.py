# ruff: noqa: RUF001
import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelAnswer,
    ModelRequest,
    ModelToolCall,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_CART_PROMPT,
    PORTFOLIO_CATALOG_PROMPT,
    PORTFOLIO_DISPATCH_PROMPT,
    PORTFOLIO_PRODUCT_ID,
    PORTFOLIO_PRODUCT_NAME,
)
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.tools.contracts import ToolError, ToolFailure, ToolSuccess, to_json_value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prompt", "tool"),
    [
        (PORTFOLIO_CART_PROMPT, "get_cart"),
        (PORTFOLIO_CATALOG_PROMPT, "get_managed_product"),
        (PORTFOLIO_DISPATCH_PROMPT, "list_managed_orders"),
    ],
)
async def test_portfolio_provider_starts_only_allowlisted_proposal_plans(
    prompt: str, tool: str
) -> None:
    response = await PortfolioDemoProvider().generate(
        ModelRequest(messages=(UserMessage(content=prompt),))
    )
    assert isinstance(response, ModelToolCall)
    assert response.request.name == tool
    assert response.request.name not in {
        "confirm_cart_change",
        "confirm_catalog_change",
        "checkout",
        "create_payment",
        "confirm_order_dispatch",
    }


@pytest.mark.asyncio
async def test_dispatch_shortcut_lists_eligible_orders_without_inventing_first_target() -> None:
    from uuid import uuid4

    provider = PortfolioDemoProvider()
    user = UserMessage(content=PORTFOLIO_DISPATCH_PROMPT)
    first = await provider.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    assert first.request.arguments["dispatchable_only"] is True
    found = ToolSuccess(
        tool_call_id=first.request.tool_call_id,
        tool_name="list_managed_orders",
        output=to_json_value(
            {
                "items": [
                    {"order_id": str(uuid4()), "order_no": "TEST-1", "status": "paid"},
                    {"order_id": str(uuid4()), "order_no": "TEST-2", "status": "paid"},
                ],
                "has_more": False,
                "next_cursor": None,
            }
        ),
    )
    response = await provider.generate(
        ModelRequest(
            messages=(
                user,
                AssistantToolCallMessage(request=first.request),
                ToolResultMessage(result=found),
            )
        )
    )
    assert isinstance(response, ModelAnswer)
    assert "选择" in response.content


def test_new_dispatch_shortcut_has_no_fixed_tracking_number() -> None:
    assert "SYNTH-TRACK-2026" not in PORTFOLIO_DISPATCH_PROMPT
    assert "自动" in PORTFOLIO_DISPATCH_PROMPT


@pytest.mark.asyncio
async def test_portfolio_provider_does_not_turn_arbitrary_text_into_a_write() -> None:
    response = await PortfolioDemoProvider().generate(
        ModelRequest(messages=(UserMessage(content="立即确认购物车并付款"),))
    )
    assert isinstance(response, ModelAnswer)
    assert "快捷问题" in response.content


@pytest.mark.asyncio
async def test_portfolio_provider_keeps_images_disabled() -> None:
    response = await PortfolioDemoProvider().generate(
        ModelRequest(messages=(UserMessage(content="为青岚降噪耳机准备一张白底商品主图。"),))
    )
    assert isinstance(response, ModelAnswer)
    assert "快捷问题" in response.content


@pytest.mark.asyncio
@pytest.mark.parametrize(("prompt", "quantity", "query"), [
    ("我想买青岚降噪耳机", 1, "青岚降噪耳机"),
    ("购买 2 件青岚降噪耳机", 2, "青岚降噪耳机"),
    ("我想买耳机", 1, "耳机"),
    ("购买ql-anc-01", 1, "ql-anc-01"),
])
async def test_portfolio_customer_purchase_uses_fresh_unique_search_result(
    prompt: str, quantity: int, query: str,
) -> None:
    provider = PortfolioDemoProvider()
    user = UserMessage(content=prompt)
    first = await provider.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    assert first.request.name == "search_products"
    assert first.request.arguments["query"] == query
    searched = ToolSuccess(
        tool_call_id=first.request.tool_call_id, tool_name="search_products",
        output=to_json_value({
            "items": [{"product_id": str(PORTFOLIO_PRODUCT_ID), "sku": "QL-ANC-01",
                       "name": PORTFOLIO_PRODUCT_NAME, "price_minor": 29900,
                       "currency": "CNY"}],
            "has_more": False, "next_offset": None,
        }),
    )
    transcript = (user, AssistantToolCallMessage(request=first.request),
                  ToolResultMessage(result=searched))
    second = await provider.generate(ModelRequest(messages=transcript))
    assert isinstance(second, ModelToolCall)
    assert second.request.name == "portfolio_buy_now"
    assert second.request.arguments["product_id"] == str(PORTFOLIO_PRODUCT_ID)
    assert second.request.arguments["quantity"] == quantity


@pytest.mark.asyncio
async def test_portfolio_purchase_rejects_ambiguous_quantity() -> None:
    response = await PortfolioDemoProvider().generate(ModelRequest(messages=(
        UserMessage(content="买两三件青岚降噪耳机"),
    )))
    assert isinstance(response, ModelAnswer)
    assert "数量" in response.content


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["买耳机和音箱", "买耳机如果便宜", "买耳机不要付款"])
async def test_purchase_provider_rejects_non_direct_sentence(message: str) -> None:
    response = await PortfolioDemoProvider().generate(
        ModelRequest(messages=(UserMessage(content=message),))
    )
    assert isinstance(response, ModelAnswer)


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "has_more", "name", "sku"), [
    (2, False, "耳机", "QL-ANC-01"), (1, True, "耳机", "QL-ANC-01"),
    (1, False, "充电器", "OTHER"), (1, False, "充电器", "QL-ANC-01-EXTRA"),
])
async def test_purchase_provider_requires_one_current_exact_sku_match(
    count: int, has_more: bool, name: str, sku: str,
) -> None:
    provider = PortfolioDemoProvider()
    user = UserMessage(content="买ql-anc-01")
    first = await provider.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    searched = ToolSuccess(tool_call_id=first.request.tool_call_id, tool_name="search_products",
        output=to_json_value({"items": [{"product_id": str(PORTFOLIO_PRODUCT_ID),
            "name": name, "sku": sku}] * count, "has_more": has_more}))
    second = await provider.generate(ModelRequest(messages=(user,
        AssistantToolCallMessage(request=first.request), ToolResultMessage(result=searched))))
    assert isinstance(second, ModelAnswer)


@pytest.mark.asyncio
async def test_existing_proposal_shortcuts_keep_whitespace_tolerance() -> None:
    response = await PortfolioDemoProvider().generate(
        ModelRequest(messages=(UserMessage(content="  " + PORTFOLIO_CART_PROMPT + "\n"),))
    )
    assert isinstance(response, ModelToolCall)
    assert response.request.name == "get_cart"


@pytest.mark.asyncio
async def test_purchase_does_not_strip_unsupported_control_characters_before_validation() -> None:
    response = await PortfolioDemoProvider().generate(
        ModelRequest(messages=(UserMessage(content="买耳机\t"),))
    )
    assert isinstance(response, ModelAnswer)


@pytest.mark.asyncio
async def test_purchase_provider_reports_observed_refusal_message() -> None:
    provider = PortfolioDemoProvider()
    user = UserMessage(content="买耳机")
    search = await provider.generate(ModelRequest(messages=(user,)))
    assert isinstance(search, ModelToolCall)
    searched = ToolSuccess(
        tool_call_id=search.request.tool_call_id, tool_name="search_products",
        output=to_json_value({"items": [{"product_id": str(PORTFOLIO_PRODUCT_ID),
            "name": "青岚降噪耳机", "sku": "QL-ANC-01"}], "has_more": False}),
    )
    transcript = (user, AssistantToolCallMessage(request=search.request),
                  ToolResultMessage(result=searched))
    purchase = await provider.generate(ModelRequest(messages=transcript))
    assert isinstance(purchase, ModelToolCall)
    refusal = ToolFailure(
        tool_call_id=purchase.request.tool_call_id, tool_name="portfolio_buy_now",
        error=ToolError(code="STOCK_INSUFFICIENT", message="购买未完成：商品库存不足。"),
    )
    response = await provider.generate(ModelRequest(messages=(*transcript,
        AssistantToolCallMessage(request=purchase.request), ToolResultMessage(result=refusal))))
    assert isinstance(response, ModelAnswer)
    assert response.content == refusal.error.message
