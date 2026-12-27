"""Offline deterministic tool decisions for the documented demo scenes only."""

# User-facing Chinese prose intentionally uses native punctuation.
# ruff: noqa: RUF001

from collections.abc import Mapping

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.demo.fixtures import (
    DEMO_FOREIGN_PRODUCT,
    DEMO_INACTIVE_PRODUCT,
    DEMO_ORDER_NO,
    DEMO_OTHER_ORDER_NO,
    DEMO_PRODUCT,
    DEMO_PROMPTS,
    DEMO_WIRED_PRODUCT,
)
from ecommerce_agent.tools.contracts import (
    JsonObject,
    JsonValue,
    ToolCallRequest,
    ToolFailure,
    ToolSuccess,
    to_json_object,
    to_mutable_json_value,
)
from ecommerce_agent.tools.schemas.catalog import GetProductDetailOutput, SearchProductsOutput
from ecommerce_agent.tools.schemas.order import GetOrderOutput
from ecommerce_agent.tools.schemas.order_status import GetOrderStatusOutput

_SCOPE = (
    "这是离线确定性演示，仅支持演示商品搜索、商品详情、订单详情和物流查询；请使用页面中的演示问题。"
)
_INVALID = "无法完成本次演示查询：当前工具结果或对话步骤不符合演示范围，请重新发起演示问题。"
_UNAVAILABLE = "无法查询该资源：资源不存在、不可访问或暂不可用；请检查演示问题后重试。"
_PLANS = (
    ("search_products",),
    ("get_product_detail",),
    ("get_order",),
    ("get_order_status",),
    ("search_products", "get_product_detail", "get_order", "get_order_status"),
    ("get_order",),
    ("get_product_detail",),
    ("get_product_detail",),
    ("get_product_detail",),
)
type Observation = (
    SearchProductsOutput | GetProductDetailOutput | GetOrderOutput | GetOrderStatusOutput
)


def _arguments(scene: int, name: str, observations: list[Observation]) -> JsonObject:
    if name == "search_products":
        return to_json_object({"query": "耳机", "limit": 5, "offset": 0})
    if name in {"get_order", "get_order_status"}:
        return to_json_object({"order_no": DEMO_OTHER_ORDER_NO if scene == 5 else DEMO_ORDER_NO})
    product_id = {
        6: DEMO_FOREIGN_PRODUCT,
        7: DEMO_INACTIVE_PRODUCT,
        8: DEMO_WIRED_PRODUCT,
    }.get(scene, DEMO_PRODUCT)
    if scene == 4:
        if not observations or not isinstance(observations[0], SearchProductsOutput):
            raise ValueError("Invalid demo observation")
        if not observations[0].items:
            raise ValueError("Invalid demo observation")
        product_id = observations[0].items[0].product_id
    return to_json_object({"product_id": str(product_id)})


def _matches_call(actual: ToolCallRequest, expected: ToolCallRequest) -> bool:
    # Demo arguments are flat JSON scalars. Python equality alone accepts False == 0.
    return (
        actual.name == expected.name
        and actual.tool_call_id == expected.tool_call_id
        and actual.arguments.keys() == expected.arguments.keys()
        and all(
            type(actual.arguments[name]) is type(value) and actual.arguments[name] == value
            for name, value in expected.arguments.items()
        )
    )


def _validate_numbers(value: JsonValue) -> None:
    if isinstance(value, Mapping):
        for name, item in value.items():
            if (
                name
                in {
                    "price_minor",
                    "unit_price_minor",
                    "total_amount_minor",
                    "quantity",
                    "line_no",
                    "next_offset",
                }
                and item is not None
                and (type(item) is not int or item < 0)
            ):
                raise ValueError("Invalid demo observation")
            _validate_numbers(item)
    elif isinstance(value, tuple):
        if len(value) > 50:
            raise ValueError("Invalid demo observation")
        for item in value:
            _validate_numbers(item)


def _observation(name: str, result: ToolSuccess) -> Observation:
    _validate_numbers(result.output)
    raw = to_mutable_json_value(result.output)
    if name == "search_products":
        parsed = SearchProductsOutput.model_validate(raw)
        if len(parsed.items) > 5:
            raise ValueError("Invalid demo observation")
        return parsed
    if name == "get_product_detail":
        return GetProductDetailOutput.model_validate(raw)
    if name == "get_order":
        return GetOrderOutput.model_validate(raw)
    return GetOrderStatusOutput.model_validate(raw)


def _text(value: str, maximum: int = 200) -> str:
    if not value.strip() or len(value) > maximum:
        raise ValueError("Invalid demo observation")
    return value


def _money(amount: int | None, currency: str | None) -> str:
    if amount is None or currency is None:
        return "金额未提供"
    if (
        type(amount) is not int
        or amount < 0
        or len(currency) != 3
        or not currency.isascii()
        or not currency.isupper()
    ):
        raise ValueError("Invalid demo observation")
    major, minor = divmod(amount, 100)
    return f"{major}.{minor:02d} {currency}"


def _answer(observations: list[Observation]) -> str:
    parts: list[str] = []
    for result in observations:
        if isinstance(result, SearchProductsOutput):
            products = "；".join(
                f"{_text(item.name)}，{_money(item.price_minor, item.currency)}"
                for item in result.items
            )
            parts.append(
                f"搜索结果：{products}。" if products else "本次搜索没有找到可见的在售商品。"
            )
        elif isinstance(result, GetProductDetailOutput):
            parts.append(
                f"当前目录：{_text(result.name)}，{_money(result.price_minor, result.currency)}。"
                f"{_text(result.description, 2000)}"
            )
        elif isinstance(result, GetOrderOutput):
            items = "；".join(
                f"{_text(item.product_name_snapshot)}，数量 {item.quantity}，"
                f"历史单价 {_money(item.unit_price_minor, result.currency)}"
                for item in result.items
            )
            parts.append(
                f"订单 {_text(result.order_no, 64)}：历史快照 {items or '暂无明细'}；"
                f"订单合计 {_money(result.total_amount_minor, result.currency)}。"
            )
        else:
            shipment = result.shipment
            if shipment is None:
                parts.append(f"订单 {_text(result.order_no, 64)} 暂无物流信息。")
            else:
                status = {
                    "label_created": "已创建运单",
                    "in_transit": "运输中",
                    "out_for_delivery": "派送中",
                    "delivered": "已送达",
                    "exception": "物流异常",
                }[shipment.status.value]
                parts.append(
                    f"物流：{_text(shipment.carrier, 100)}，"
                    f"运单 {_text(shipment.tracking_number, 100)}，{status}。"
                )
                if shipment.latest_event is not None:
                    parts.append(_text(shipment.latest_event.description, 500))
    return "\n".join(parts)


class DeterministicDemoProvider:
    """No mutable request index, transcript cache, fixture-row lookup or I/O clients."""

    async def generate(self, request: ModelRequest) -> ModelResponse:
        latest = next(
            (
                index
                for index in range(len(request.messages) - 1, -1, -1)
                if isinstance(request.messages[index], UserMessage)
            ),
            None,
        )
        if latest is None:
            return ModelAnswer(content=_SCOPE)
        user = request.messages[latest]
        assert isinstance(user, UserMessage)
        try:
            scene = DEMO_PROMPTS.index(user.content.strip())
        except ValueError:
            followups = {
                "这个商品多少钱？": "get_product_detail",
                "查看这个商品的详情。": "get_product_detail",
                "查询这个订单的物流。": "get_order_status",
                "这个订单的详情呢？": "get_order",
            }
            tool = followups.get(user.content.strip())
            if tool is None:
                return ModelAnswer(content=_SCOPE)
            refs = request.references
            if tool == "get_product_detail":
                if len(refs.product_ids) != 1 or refs.products_truncated:
                    return ModelAnswer(content="请选择一个商品，或请提供明确的商品 ID。")
                followup_arguments = to_json_object({"product_id": str(refs.product_ids[0])})
            else:
                if len(refs.order_numbers) != 1 or refs.orders_truncated:
                    return ModelAnswer(content="请选择一个订单，或请提供明确的订单号。")
                followup_arguments = to_json_object({"order_no": refs.order_numbers[0]})
            scene = 9
        else:
            tool = None
            followup_arguments = to_json_object({})
        transcript = request.messages[latest + 1 :]
        plan = (tool,) if tool is not None else _PLANS[scene]
        if len(transcript) % 2 or len(transcript) > len(plan) * 2:
            return ModelAnswer(content=_INVALID)
        observations: list[Observation] = []
        try:
            for index in range(0, len(transcript), 2):
                step = index // 2
                call, message = transcript[index], transcript[index + 1]
                expected = ToolCallRequest(
                    tool_call_id=f"demo-{scene}-{step}",
                    name=plan[step],
                    arguments=(
                        followup_arguments
                        if tool is not None
                        else _arguments(scene, plan[step], observations)
                    ),
                )
                if (
                    not isinstance(call, AssistantToolCallMessage)
                    or not _matches_call(call.request, expected)
                    or not isinstance(message, ToolResultMessage)
                    or message.result.tool_call_id != expected.tool_call_id
                    or message.result.tool_name != expected.name
                ):
                    return ModelAnswer(content=_INVALID)
                if isinstance(message.result, ToolFailure):
                    return ModelAnswer(content=_UNAVAILABLE)
                observation = _observation(expected.name, message.result)
                if (
                    isinstance(observation, GetProductDetailOutput)
                    and str(observation.product_id) != expected.arguments["product_id"]
                ):
                    return ModelAnswer(content=_INVALID)
                if (
                    isinstance(observation, (GetOrderOutput, GetOrderStatusOutput))
                    and observation.order_no != expected.arguments["order_no"]
                ):
                    return ModelAnswer(content=_INVALID)
                observations.append(observation)
            step = len(observations)
            if step == len(plan):
                return ModelAnswer(content=_answer(observations))
            return ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id=f"demo-{scene}-{step}",
                    name=plan[step],
                    arguments=(
                        followup_arguments
                        if tool is not None
                        else _arguments(scene, plan[step], observations)
                    ),
                )
            )
        except (ValueError, TypeError, KeyError):
            return ModelAnswer(content=_INVALID)
