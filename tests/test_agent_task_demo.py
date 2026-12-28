import json
from collections.abc import Mapping
from uuid import UUID

import pytest
from pydantic import BaseModel

# ruff: noqa: RUF001
from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ModelAnswer,
    ModelMessage,
    ModelRequest,
    ModelToolCall,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.runtime.task_results import verify_task_answer
from ecommerce_agent.commerce.agent_aftersales import (
    AfterSaleContextInput,
    PolicySearch,
    PrepareAfterSale,
)
from ecommerce_agent.commerce.cart_proposals import CartProposalInput
from ecommerce_agent.commerce.customer_orders import CustomerOrdersQuery
from ecommerce_agent.commerce.shopping import CompareProducts, ProductFilter, PurchasePlan
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CART_PROMPT, PORTFOLIO_PRODUCT_ID
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.tools.contracts import (
    ToolDefinition,
    ToolError,
    ToolFailure,
    ToolSuccess,
    to_json_object,
    to_mutable_json_value,
)
from ecommerce_agent.tools.schemas.cart import GetCartArguments
from ecommerce_agent.tools.schemas.catalog import GetProductDetailArguments
from tests.fakes.tools import StubTool


@pytest.mark.asyncio
@pytest.mark.parametrize("prices", [(13900, 39900, 21900), (60000, 65000, 70000)])
async def test_demo_plan_respects_total_budget_using_current_compared_prices(
    prices: tuple[int, ...],
) -> None:
    products = [
        {"product_id": str(i), "price_minor": amount, "currency": "CNY", "available": 1}
        for i, amount in enumerate(prices)
    ]
    messages: list[ModelMessage] = [
        SystemMessage(content="当前任务为选购"),
        UserMessage(content="多条件选购：数码，预算500元人民币，比较候选"),
    ]
    for name in ("search_products_filtered", "compare_products"):
        messages.append(
            ToolResultMessage(
                result=ToolSuccess(
                    tool_call_id=name, tool_name=name, output=to_json_object({"items": products})
                )
            )
        )
    result = await PortfolioDemoProvider().generate(
        ModelRequest(messages=tuple(messages), tools=(StubTool("quote_purchase_plan").definition,))
    )
    if prices[0] > 50000:
        assert isinstance(result, ModelAnswer) and "needs_input" in result.content
    else:
        assert isinstance(result, ModelToolCall)
        lines = result.request.arguments["lines"]
        assert isinstance(lines, tuple)
        subtotal = 0
        for line in lines:
            assert isinstance(line, Mapping)
            identity = line["product_id"]
            assert isinstance(identity, str)
            subtotal += prices[int(identity)]
        assert subtotal <= 50000
        assert len(lines) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,prompt,tool",
    (
        ("选购", "多条件选购：数码，预算500元人民币，比较候选", "search_products_filtered"),
        ("商家运营", "为公开演示商品优化文案", "get_managed_product"),
        ("售后", "售后申请订单 PUBLIC-001：商品损坏", "get_aftersales_context"),
    ),
)
async def test_new_offline_demo_uses_task_tools(mode: str, prompt: str, tool: str) -> None:
    request = ModelRequest(
        messages=(SystemMessage(content="当前任务为" + mode), UserMessage(content=prompt)),
        tools=(StubTool(tool).definition,),
    )
    result = await PortfolioDemoProvider().generate(request)
    assert isinstance(result, ModelToolCall) and result.request.name == tool
    if tool == "search_products_filtered":
        assert result.request.arguments["max_price_minor"] == 50000
        assert result.request.arguments["currency"] == "CNY"
    if tool == "get_aftersales_context":
        assert result.request.arguments["order_no"] == "PUBLIC-001"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "label,prompt,name",
    [
        ("选购", "多条件选购：数码，预算500元", "search_products_filtered"),
        ("商家运营", "优化公开商品", "get_managed_product"),
        ("售后", "售后申请订单 PUBLIC-001：商品损坏", "get_aftersales_context"),
    ],
)
async def test_offline_task_failure_stops_without_reusing_a_tool_call_id(
    label: str, prompt: str, name: str
) -> None:
    request = ModelRequest(
        messages=(
            SystemMessage(content="当前任务为" + label),
            UserMessage(content=prompt),
            ToolResultMessage(
                result=ToolFailure(
                    tool_call_id="task-" + name,
                    tool_name=name,
                    error=ToolError(code="FAILED", message="public synthetic failure"),
                )
            ),
        ),
        tools=(StubTool(name).definition,),
    )
    result = await PortfolioDemoProvider().generate(request)
    assert isinstance(result, ModelAnswer) and "unknown" in result.content


FIRST = UUID("6277b01a-f08d-50b6-92f7-e3ccf162b3a0")
SECOND = UUID("65850e25-7864-5005-9c68-ccfb0ab0b3b4")
ORDER = UUID("e3000000-0000-4000-8000-000000000201")
POLICY = UUID("e3000000-0000-4000-8000-000000000301")
SCHEMAS: dict[str, type[BaseModel]] = {
    "search_products_filtered": ProductFilter,
    "compare_products": CompareProducts,
    "quote_purchase_plan": PurchasePlan,
    "get_product_detail": GetProductDetailArguments,
    "get_cart": GetCartArguments,
    "propose_cart_change": CartProposalInput,
    "list_customer_orders": CustomerOrdersQuery,
    "get_aftersales_context": AfterSaleContextInput,
    "search_policy": PolicySearch,
    "prepare_aftersales_request": PrepareAfterSale,
}


def observation(name: str, output: dict[str, object]) -> ToolResultMessage:
    return ToolResultMessage(
        result=ToolSuccess(
            tool_call_id="task-" + name,
            tool_name=name,
            output=to_json_object(output),
        )
    )


async def natural(
    prompt: str,
    *,
    mode: str = "选购",
    observations: tuple[ToolResultMessage, ...] = (),
    references: SessionReferences = EMPTY_REFERENCES,
    previous: str | None = None,
) -> ModelAnswer | ModelToolCall:
    history: tuple[ModelMessage, ...] = (
        (UserMessage(content=previous), AssistantMessage(content="先查看当前结果。"))
        if previous
        else ()
    )
    request = ModelRequest(
        messages=(
            SystemMessage(content="当前任务为" + mode),
            *history,
            UserMessage(content=prompt),
            *observations,
        ),
        references=references,
        tools=tuple(
            ToolDefinition(
                name=name,
                description="Actual customer task contract.",
                input_schema=to_json_object(schema.model_json_schema()),
            )
            for name, schema in SCHEMAS.items()
        ),
    )
    result = await PortfolioDemoProvider().generate(request)
    assert isinstance(result, (ModelAnswer, ModelToolCall))
    if isinstance(result, ModelToolCall):
        SCHEMAS[result.request.name].model_validate(to_mutable_json_value(result.request.arguments))
    return result


def refs(**updates: object) -> SessionReferences:
    return SessionReferences.model_validate(
        {
            "selected_task": "shopping",
            "candidate_product_ids": [str(SECOND), str(FIRST)],
            "selected_constraints": {
                "product_type": "headphones",
                "currency": "CNY",
                "max_price_minor": 40_000,
                "excluded_wearing_styles": ["in_ear"],
                "use_case": "commute",
                "max_weight_g": 300,
                "min_battery_hours": 30,
            },
            **updates,
        }
    )


def product(id_: UUID, price: int = 24_900) -> dict[str, object]:
    return {
        "product_id": str(id_),
        "name": "合成耳机样品",
        "sku": str(id_)[:8],
        "description": "已发布演示规格",
        "category": "digital",
        "price_minor": price,
        "currency": "CNY",
        "available": 24,
        "product_version": 1,
        "published_revision": 1,
        "observed_at": "2026-10-10T12:00:00Z",
        "specifications": {
            "product_type": "headphones",
            "wearing_style": "over_ear",
            "weight_g": 210,
            "battery_hours": 32,
            "noise_cancelling": False,
            "use_cases": ["commute"],
            "source": "synthetic demo specifications",
        },
    }


def detail(id_: UUID, price: int = 24_900) -> ToolResultMessage:
    value = product(id_, price)
    return observation(
        "get_product_detail",
        {
            key: value[key]
            for key in (
                "product_id",
                "sku",
                "name",
                "description",
                "price_minor",
                "currency",
            )
        },
    )


def quote(id_: UUID, price: int = 24_900, quantity: int = 1) -> ToolResultMessage:
    return observation(
        "quote_purchase_plan",
        {
            "lines": [
                {
                    "product": product(id_, price),
                    "quantity": quantity,
                    "subtotal_minor": price * quantity,
                    "stock_sufficient": True,
                }
            ],
            "subtotal_minor": price * quantity,
            "currency": "CNY",
            "stock_sufficient": True,
            "observed_at": "2026-10-10T12:00:00Z",
            "shipping_minor": None,
            "discount_minor": None,
            "total_minor": None,
            "reserved": False,
            "requires_revalidation": True,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt",
    [
        "400元以内通勤耳机，不要入耳式",
        "commuting headphones under 400 CNY, no in-ear",
    ],
)
async def test_natural_shopping_uses_structured_conditions_without_shortcut(prompt: str) -> None:
    result = await natural(prompt)
    assert isinstance(result, ModelToolCall) and result.request.name == "search_products_filtered"
    args = result.request.arguments
    assert args["product_type"] == "headphones"
    assert args["currency"] == "CNY" and args["max_price_minor"] == 40_000
    assert args["use_case"] == "commute" and args["excluded_wearing_styles"] == ("in_ear",)
    assert args.get("wearing_style") is None
    assert args.get("query", "") in {"", "耳机", "headphones"}


@pytest.mark.asyncio
async def test_only_budget_change_preserves_other_shopping_conditions() -> None:
    result = await natural("预算改成250元", references=refs())
    assert isinstance(result, ModelToolCall) and result.request.name == "search_products_filtered"
    args = result.request.arguments
    assert args["max_price_minor"] == 25_000
    assert args["excluded_wearing_styles"] == ("in_ear",)
    assert args["max_weight_g"] == 300 and args["min_battery_hours"] == 30
    assert args["use_case"] == "commute" and args["currency"] == "CNY"


@pytest.mark.asyncio
async def test_new_task_does_not_inherit_other_task_constraints() -> None:
    result = await natural("300元以内办公耳机，包耳式", references=refs(selected_task="aftersales"))
    assert isinstance(result, ModelToolCall)
    assert result.request.arguments["max_price_minor"] == 30_000
    assert result.request.arguments["wearing_style"] == "over_ear"
    assert result.request.arguments.get("max_weight_g") is None
    assert not result.request.arguments.get("excluded_wearing_styles")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prompt", "field"),
    [
        ("帮我挑耳机", "budget"),
        ("帮我选耳机，预算400", "currency"),
        ("预算400元，帮我选一个", "product_type"),
    ],
)
async def test_missing_shopping_conditions_are_specific_questions(prompt: str, field: str) -> None:
    result = await natural(prompt)
    assert isinstance(result, ModelAnswer)
    envelope = json.loads(result.content)
    assert envelope["outcome"] == "needs_input" and field in envelope["clarification_fields"]
    assert "快捷" not in envelope["content"]


@pytest.mark.asyncio
async def test_weight_battery_and_sort_are_parsed_into_bounded_filters() -> None:
    result = await natural("预算400元通勤耳机，包耳式，250克以内，续航至少30小时，按价格从低到高")
    assert isinstance(result, ModelToolCall)
    assert result.request.arguments["max_weight_g"] == 250
    assert result.request.arguments["min_battery_hours"] == 30
    assert result.request.arguments["sort_by"] == "price_asc"


@pytest.mark.asyncio
async def test_natural_comparison_retains_display_order_and_cites_current_specs() -> None:
    items = [product(SECOND, 34_900), product(FIRST)]
    searched = observation("search_products_filtered", {"items": items, "has_more": False})
    compared = await natural("400元以内通勤耳机，不要入耳式，比较候选", observations=(searched,))
    assert isinstance(compared, ModelToolCall) and compared.request.name == "compare_products"
    assert compared.request.arguments["product_ids"] == (str(SECOND), str(FIRST))
    current = observation("compare_products", {"items": items, "has_more": False})
    result = await natural(
        "400元以内通勤耳机，不要入耳式，比较候选",
        observations=(searched, current),
    )
    assert isinstance(result, ModelAnswer)
    envelope = json.loads(result.content)
    assert any(f["path"] == "items.0.specifications.weight_g" for f in envelope["facts"])
    assert all(f["tool_call_id"] == current.result.tool_call_id for f in envelope["facts"])
    _, verified = verify_task_answer("shopping", result.content, (searched.result, current.result))
    assert verified.data.outcome == "verified"


@pytest.mark.asyncio
async def test_second_candidate_selection_uses_ordered_reference_and_rereads_detail() -> None:
    result = await natural("选第二款", references=refs())
    assert isinstance(result, ModelToolCall) and result.request.name == "get_product_detail"
    assert result.request.arguments["product_id"] == str(FIRST)


@pytest.mark.asyncio
async def test_explicit_product_id_overrides_truncation_and_ordinal() -> None:
    result = await natural(
        f"我选商品 {SECOND}，不是第二款", references=refs(products_truncated=True)
    )
    assert isinstance(result, ModelToolCall) and result.request.name == "get_product_detail"
    assert result.request.arguments["product_id"] == str(SECOND)


@pytest.mark.asyncio
async def test_truncated_or_legacy_ids_do_not_authorize_ordinal_selection() -> None:
    for references in (
        refs(products_truncated=True),
        refs(candidate_product_ids=(), product_ids=(SECOND, FIRST)),
    ):
        result = await natural("选第二款", references=references)
        assert isinstance(result, ModelAnswer)
        assert "product_id" in json.loads(result.content)["clarification_fields"]


@pytest.mark.asyncio
async def test_selected_quote_uses_current_detail_then_current_quote_facts() -> None:
    selected = refs(selected_product_id=FIRST)
    result = await natural("选第二款", references=selected, observations=(detail(FIRST, 25_900),))
    assert isinstance(result, ModelToolCall) and result.request.name == "quote_purchase_plan"
    assert result.request.arguments["lines"] == (
        to_json_object({"product_id": str(FIRST), "quantity": 1}),
    )
    current = quote(FIRST, 26_900)
    result = await natural(
        "选第二款", references=selected, observations=(detail(FIRST, 25_900), current)
    )
    assert isinstance(result, ModelAnswer)
    envelope = json.loads(result.content)
    assert all(f["tool_call_id"] == current.result.tool_call_id for f in envelope["facts"])
    assert any(f["value"] == 26_900 for f in envelope["facts"])
    assert not any(f["path"].endswith("total_minor") and f["value"] == 0 for f in envelope["facts"])


@pytest.mark.asyncio
async def test_add_more_reads_cart_and_proposes_total_quantity_with_actual_contract() -> None:
    selected = refs(selected_product_id=FIRST)
    checked = detail(FIRST)
    result = await natural("给这款再加2件到购物车", references=selected, observations=(checked,))
    assert isinstance(result, ModelToolCall) and result.request.name == "get_cart"
    assert result.request.arguments == to_json_object({"offset": 0, "limit": 10})
    cart = observation(
        "get_cart",
        {
            "cart_version": 7,
            "item_count": 1,
            "items": [{"product_id": str(FIRST), "quantity": 1}],
            "currency": "CNY",
            "total_amount_minor": 24_900,
            "has_more": False,
            "next_offset": None,
        },
    )
    result = await natural(
        "给这款再加2件到购物车", references=selected, observations=(checked, cart)
    )
    assert isinstance(result, ModelToolCall) and result.request.name == "quote_purchase_plan"
    lines = result.request.arguments["lines"]
    assert isinstance(lines, tuple) and isinstance(lines[0], Mapping)
    assert lines[0]["quantity"] == 3
    current = quote(FIRST, quantity=3)
    result = await natural(
        "给这款再加2件到购物车",
        references=selected,
        observations=(checked, cart, current),
    )
    assert isinstance(result, ModelToolCall) and result.request.name == "propose_cart_change"
    assert result.request.arguments == to_json_object({"product_id": str(FIRST), "quantity": 3})
    proposed = observation(
        "propose_cart_change",
        {
            "proposal_id": str(POLICY),
            "status": "pending",
            "product_id": str(FIRST),
            "quantity": 3,
            "requires_explicit_confirmation": True,
        },
    )
    result = await natural(
        "给这款再加2件到购物车",
        references=selected,
        observations=(checked, cart, current, proposed),
    )
    assert isinstance(result, ModelAnswer)
    _, verified = verify_task_answer(
        "shopping",
        result.content,
        tuple(m.result for m in (checked, cart, current, proposed)),
    )
    assert verified.data.outcome == "needs_confirmation"


@pytest.mark.asyncio
async def test_cart_quantity_and_unseen_cart_page_are_not_guessed() -> None:
    selected = refs(selected_product_id=FIRST)
    cart = observation("get_cart", {"items": [], "has_more": True, "next_offset": 10})
    for prompt in ("加入购物车", "再加2件到购物车", "把总数设为100件"):
        result = await natural(prompt, references=selected, observations=(detail(FIRST), cart))
        assert isinstance(result, ModelAnswer)
        assert "quantity" in json.loads(result.content)["clarification_fields"]


@pytest.mark.asyncio
async def test_no_match_does_not_invent_a_quote_or_recommendation() -> None:
    result = await natural(
        "100元以内通勤耳机，不要入耳式",
        observations=(observation("search_products_filtered", {"items": [], "has_more": False}),),
    )
    assert isinstance(result, ModelAnswer)
    envelope = json.loads(result.content)
    assert envelope["outcome"] == "needs_input" and not envelope["facts"]
    assert "没有" in envelope["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [
    "签收后几天内可以退货？", "请问退货需要满足什么条件？", "在哪里申请退货？",
])
async def test_policy_query_quotes_current_policy_without_selecting_an_order(prompt: str) -> None:
    result = await natural(prompt, mode="售后")
    assert isinstance(result, ModelToolCall) and result.request.name == "search_policy"
    policy = {
        "title": "退货规则", "source": "服务中心", "version": 3,
        "text": "签收后七天内，商品完好可从订单详情申请退货。",
    }
    observed = observation("search_policy", {"items": [policy]})
    result = await natural(prompt, mode="售后", observations=(observed,))
    assert isinstance(result, ModelAnswer)
    text, block = verify_task_answer("aftersales", result.content, (observed.result,))
    assert block.data.intent == "policy_query" and block.data.outcome == "verified"
    assert not block.data.clarification_fields
    assert all(str(value) in text for value in policy.values())
    assert "确认" not in text and "请选择" not in text


@pytest.mark.asyncio
async def test_aftersales_without_order_lists_owned_orders_then_requests_selection() -> None:
    result = await natural("帮我退货，商品损坏", mode="售后")
    assert isinstance(result, ModelToolCall) and result.request.name == "list_customer_orders"
    orders = observation(
        "list_customer_orders",
        {
            "items": [
                {
                    "order_id": str(ORDER),
                    "order_no": "PUBLIC-001",
                    "status": "paid",
                    "currency": "CNY",
                    "total_amount_minor": 29_900,
                    "created_at": "2026-10-10T12:00:00Z",
                    "item_names": ["合成耳机"],
                }
            ],
            "has_more": False,
            "next_cursor": None,
            "observed_at": "2026-10-10T12:00:00Z",
        },
    )
    result = await natural("帮我退货，商品损坏", mode="售后", observations=(orders,))
    assert isinstance(result, ModelAnswer)
    envelope = json.loads(result.content)
    assert "order_no" in envelope["clarification_fields"]
    assert any(f["path"] == "items.0.order_no" for f in envelope["facts"])


def order_context() -> ToolResultMessage:
    return observation(
        "get_aftersales_context",
        {
            "order_id": str(ORDER),
            "order_no": "PUBLIC-001",
            "status": "paid",
            "currency": "CNY",
            "total_amount_minor": 29_900,
            "cases": [],
            "observed_at": "2026-10-10T12:00:00Z",
            "historical_policy_applicability": "requires_review",
        },
    )


@pytest.mark.asyncio
async def test_aftersales_selection_reads_order_and_clarifies_missing_reason() -> None:
    selected = SessionReferences(
        selected_task="aftersales", order_numbers=("PUBLIC-002", "PUBLIC-001")
    )
    result = await natural("选第二笔办理售后", mode="售后", references=selected)
    assert isinstance(result, ModelToolCall) and result.request.name == "get_aftersales_context"
    assert result.request.arguments["order_no"] == "PUBLIC-001"
    result = await natural(
        "选择订单 PUBLIC-001 办理售后",
        mode="售后",
        observations=(order_context(),),
    )
    assert isinstance(result, ModelAnswer)
    assert "reason" in json.loads(result.content)["clarification_fields"]


@pytest.mark.asyncio
async def test_aftersales_natural_reason_and_policy_prepare_only_confirmable_application() -> None:
    context = order_context()
    selected = SessionReferences(selected_task="aftersales", order_numbers=("PUBLIC-001",))
    result = await natural(
        "商品损坏，申请退货", mode="售后", references=selected, observations=(context,)
    )
    assert isinstance(result, ModelToolCall) and result.request.name == "search_policy"
    assert result.request.arguments["query"] == "returns"
    policies = observation(
        "search_policy",
        {
            "items": [
                {
                    "id": str(POLICY),
                    "title": "合成退货政策",
                    "source": "synthetic demo policy",
                    "version": 1,
                    "published": True,
                }
            ]
        },
    )
    result = await natural(
        "商品损坏，申请退货",
        mode="售后",
        references=selected,
        observations=(context, policies),
    )
    assert isinstance(result, ModelToolCall) and result.request.name == "prepare_aftersales_request"
    assert result.request.arguments["order_id"] == str(ORDER)
    reason = result.request.arguments["reason"]
    assert isinstance(reason, str) and "商品损坏" in reason
    assert result.request.arguments["policy_ids"] == (str(POLICY),)
    proposed = observation(
        "prepare_aftersales_request",
        {
            "status": "pending",
            "requires_explicit_confirmation": True,
            "proposal_id": str(POLICY),
        },
    )
    result = await natural(
        "商品损坏，申请退货",
        mode="售后",
        references=selected,
        observations=(context, policies, proposed),
    )
    assert isinstance(result, ModelAnswer)
    assert "已退款" not in result.content and "退款到账" not in result.content
    _, verified = verify_task_answer(
        "aftersales",
        result.content,
        (context.result, policies.result, proposed.result),
    )
    assert verified.data.outcome == "needs_confirmation"


@pytest.mark.asyncio
async def test_aftersales_reason_can_follow_order_choice_without_cross_task_reuse() -> None:
    selected = SessionReferences(selected_task="aftersales", order_numbers=("PUBLIC-001",))
    result = await natural(
        "选第一笔",
        mode="售后",
        references=selected,
        previous="帮我退货，商品损坏",
        observations=(order_context(),),
    )
    assert isinstance(result, ModelToolCall) and result.request.name == "search_policy"
    result = await natural(
        "选第一笔",
        mode="售后",
        references=selected.model_copy(update={"selected_task": "shopping"}),
        previous="帮我退货，商品损坏",
        observations=(order_context(),),
    )
    assert (
        isinstance(result, ModelAnswer)
        and "reason" in json.loads(result.content)["clarification_fields"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prompt", "currency"),
    [
        ("99.99美元以内办公耳机，包耳式", "USD"),
        ("99.99欧元以内办公耳机，包耳式", "EUR"),
        ("office headphones, budget USD 99.99, over-ear", "USD"),
    ],
)
async def test_explicit_budget_currency_and_decimal_minor_units(
    prompt: str,
    currency: str,
) -> None:
    result = await natural(prompt)
    assert isinstance(result, ModelToolCall) and result.request.name == "search_products_filtered"
    assert result.request.arguments["currency"] == currency
    assert result.request.arguments["max_price_minor"] == 9999


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("wearing_style", "in_ear"),
        ("weight_g", 301),
        ("battery_hours", None),
    ],
)
async def test_current_specification_change_stops_cart_proposal(
    field: str,
    value: object,
) -> None:
    selected = refs(selected_product_id=FIRST)
    changed = product(FIRST)
    specifications = changed["specifications"]
    assert isinstance(specifications, dict)
    specifications[field] = value
    current = observation(
        "quote_purchase_plan",
        {
            "lines": [
                {
                    "product": changed,
                    "quantity": 1,
                    "subtotal_minor": 24_900,
                    "stock_sufficient": True,
                }
            ],
            "subtotal_minor": 24_900,
            "currency": "CNY",
            "stock_sufficient": True,
        },
    )
    cart = observation("get_cart", {"items": [], "has_more": False})
    result = await natural(
        "给这款加1件到购物车",
        references=selected,
        observations=(detail(FIRST), cart, current),
    )
    assert isinstance(result, ModelAnswer)
    assert json.loads(result.content)["outcome"] == "needs_input"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt",
    [
        "400元通勤耳机，包耳式，续航30小时",
        "commuting headphones under 400 CNY, over-ear, at least 30 hours of battery",
    ],
)
async def test_explicit_battery_requirement_is_not_silently_dropped(prompt: str) -> None:
    result = await natural(prompt)
    assert isinstance(result, ModelToolCall)
    assert result.request.arguments["min_battery_hours"] == 30


@pytest.mark.asyncio
async def test_quantity_reply_continues_pending_cart_request_with_final_total() -> None:
    selected = refs(selected_product_id=FIRST)
    cart = observation("get_cart", {"items": [], "has_more": False})
    result = await natural(
        "2件",
        references=selected,
        previous="把这款加入购物车",
        observations=(detail(FIRST), cart),
    )
    assert isinstance(result, ModelToolCall) and result.request.name == "quote_purchase_plan"
    lines = result.request.arguments["lines"]
    assert isinstance(lines, tuple) and isinstance(lines[0], Mapping)
    assert lines[0]["quantity"] == 2
    result = await natural(
        "2件",
        references=selected,
        previous="把这款加入购物车",
        observations=(detail(FIRST), cart, quote(FIRST, quantity=2)),
    )
    assert isinstance(result, ModelToolCall) and result.request.name == "propose_cart_change"
    assert result.request.arguments["quantity"] == 2


@pytest.mark.asyncio
async def test_auto_routed_existing_cart_shortcut_keeps_its_fixed_product_and_total() -> None:
    result = await natural(PORTFOLIO_CART_PROMPT)
    assert isinstance(result, ModelToolCall) and result.request.name == "get_product_detail"
    assert result.request.arguments["product_id"] == str(PORTFOLIO_PRODUCT_ID)
    checked = detail(PORTFOLIO_PRODUCT_ID, 29_900)
    result = await natural(PORTFOLIO_CART_PROMPT, observations=(checked,))
    assert isinstance(result, ModelToolCall) and result.request.name == "get_cart"
    cart = observation("get_cart", {"items": [], "has_more": False})
    result = await natural(PORTFOLIO_CART_PROMPT, observations=(checked, cart))
    assert isinstance(result, ModelToolCall) and result.request.name == "quote_purchase_plan"
    current = quote(PORTFOLIO_PRODUCT_ID, 29_900, quantity=2)
    result = await natural(PORTFOLIO_CART_PROMPT, observations=(checked, cart, current))
    assert isinstance(result, ModelToolCall) and result.request.name == "propose_cart_change"
    assert result.request.arguments == to_json_object(
        {
            "product_id": str(PORTFOLIO_PRODUCT_ID),
            "quantity": 2,
        }
    )
