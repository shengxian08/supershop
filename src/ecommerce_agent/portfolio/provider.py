"""Offline deterministic decisions for the documented portfolio flows."""
# ruff: noqa: RUF001, E501

import json
import re
from collections.abc import Mapping

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.interaction import WorkflowPlan
from ecommerce_agent.agent.runtime.dispatch import BATCH_TOOL, order_number, resume_supplement
from ecommerce_agent.demo.fixtures import DEMO_PROMPTS
from ecommerce_agent.demo.provider import DeterministicDemoProvider
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_BUY_ANSWER,
    PORTFOLIO_CART_PROMPT,
    PORTFOLIO_CATALOG_PROMPT,
    PORTFOLIO_DISPATCH_PROMPT,
    PORTFOLIO_PRODUCT_ID,
)
from ecommerce_agent.portfolio.purchase_intent import parse_purchase_intent
from ecommerce_agent.tools.contracts import (
    JsonObject,
    ToolCallRequest,
    ToolFailure,
    ToolSuccess,
    to_json_object,
    to_mutable_json_value,
)

_SCENES = {
    PORTFOLIO_CART_PROMPT: ("get_cart", "propose_cart_change"),
    PORTFOLIO_CATALOG_PROMPT: ("get_managed_product", "propose_catalog_change"),
}
_LEGACY_DISPATCH_PROMPT = "为待发货订单使用模拟承运商和运单号 SYNTH-TRACK-2026 准备发货提案。"
_BUY_PLAN = ("search_products", "portfolio_buy_now")
_SCOPE = "这是作品集离线演示。请使用页面提供的合成数据快捷问题，或明确购买单种商品的名称和数量（1 到 5 件）；所有外部供应商均为模拟。"
_INVALID = "演示步骤与当前合成数据不一致，请刷新后从快捷问题重新开始。"
_BUY_UNAVAILABLE = "购买未完成，请确认商品、数量、库存和订单状态后重试。"


def _output(transcript: tuple[object, ...], step: int) -> Mapping[str, object]:
    result = transcript[step * 2 + 1]
    if not isinstance(result, ToolResultMessage) or isinstance(result.result, ToolFailure):
        raise ValueError
    if not isinstance(result.result, ToolSuccess):
        raise ValueError
    value = to_mutable_json_value(result.result.output)
    if not isinstance(value, dict):
        raise ValueError
    return value


def _arguments(prompt: str, step: int, transcript: tuple[object, ...]) -> JsonObject:
    buy = parse_purchase_intent(prompt)
    if buy:
        query = buy.query
        if step == 0:
            return to_json_object({"query": query, "limit": 5, "offset": 0})
        search = _output(transcript, 0)
        items = search.get("items")
        if (
            not isinstance(items, list)
            or len(items) != 1
            or search.get("has_more") is not False
            or not isinstance(items[0], dict)
            or not isinstance(items[0].get("name"), str)
            or not (
                query.casefold() in items[0]["name"].casefold()
                or (
                    isinstance(items[0].get("sku"), str)
                    and query.casefold() == items[0]["sku"].casefold()
                )
            )
        ):
            raise ValueError
        return to_json_object({"product_id": items[0]["product_id"], "quantity": buy.quantity})
    if prompt == PORTFOLIO_CART_PROMPT:
        return to_json_object(
            {"offset": 0, "limit": 10}
            if step == 0
            else {"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 2}
        )
    if prompt == PORTFOLIO_CATALOG_PROMPT:
        if step == 0:
            return to_json_object({"product_id": str(PORTFOLIO_PRODUCT_ID)})
        product_wrapper = _output(transcript, 0).get("product")
        if not isinstance(product_wrapper, dict):
            raise ValueError
        images = product_wrapper.get("images")
        if not isinstance(images, list):
            raise ValueError
        return to_json_object(
            {
                "operation": "update",
                "product_id": str(PORTFOLIO_PRODUCT_ID),
                "expected_version": product_wrapper.get("version"),
                "sku": None,
                "content": {
                    "name": product_wrapper.get("name"),
                    "description": product_wrapper.get("description"),
                    "price_minor": 32_900,
                    "currency": product_wrapper.get("currency"),
                    "category": product_wrapper.get("category", "other"),
                    "images": images,
                },
            }
        )
    raise ValueError


def _dispatch_response(request: ModelRequest) -> ModelResponse | None:
    users = [i for i, message in enumerate(request.messages) if isinstance(message, UserMessage)]
    if not users:
        return None
    index = users[-1]
    user = request.messages[index]
    assert isinstance(user, UserMessage)
    prompt = user.content.strip()
    system = "\n".join(message.content for message in request.messages if isinstance(message, SystemMessage))
    match = re.search(r"<WORKFLOW_DATA>\s*(.*?)\s*</WORKFLOW_DATA>", system, re.S)
    try:
        plan = WorkflowPlan.model_validate_json(match[1]) if match else None
    except ValueError:
        return None
    context = plan.dispatch_context if plan else None
    if prompt not in {PORTFOLIO_DISPATCH_PROMPT, _LEGACY_DISPATCH_PROMPT} and context is None:
        return None
    available = {tool.name for tool in request.tools}
    observations = [message.result for message in request.messages[index + 1:]
                    if isinstance(message, ToolResultMessage)]

    def answer(text: str) -> ModelAnswer:
        return ModelAnswer(content=json.dumps({"outcome": "needs_input", "content": text,
                                              "facts": []}, ensure_ascii=False))

    def call(name: str, args: Mapping[str, object]) -> ModelResponse:
        if available and name not in available:
            return answer("当前没有可用的发货准备工具，请核对任务权限后继续。")
        return ModelToolCall(request=ToolCallRequest(tool_call_id="portfolio-" + name,
            name=name, arguments=to_json_object(args)))

    if any(result.tool_name == BATCH_TOOL for result in observations):
        return answer("发货准备结果已返回，请逐笔核对提案与运单，再在界面明确确认。")
    if context is None:
        if not observations:
            return call("list_managed_orders", {"cursor": None, "dispatchable_only": True})
        return answer("请选择要准备发货的具体订单（最多8笔），不要直接确认未经核对的订单。")
    if plan and plan.clarification and not context.selected_order_ids and not context.candidates:
        number = order_number(resume_supplement(prompt, plan), context)
        if number and not any(result.tool_name == "get_managed_order" for result in observations):
            return call("get_managed_order", {"order_no": number})
    number = order_number(resume_supplement(prompt, plan), context) if plan else None
    if number and not any(result.tool_name == "get_managed_order" for result in observations):
        return call("get_managed_order", {"order_no": number})
    ui_match = re.search(r"<UI_CONTEXT_DATA>\s*(.*?)\s*</UI_CONTEXT_DATA>", system, re.S)
    try:
        ui = json.loads(ui_match[1]) if ui_match else {}
        operation = ui.get("dispatch_input", {}).get("operation", "prepare")
    except (ValueError, AttributeError):
        operation = "prepare"
    if ((not context.candidates and not context.selected_order_ids) or operation != "prepare") and not observations:
        return call("list_managed_orders", {"cursor": context.next_cursor if operation == "next_page" else None,
                                            "dispatchable_only": True})
    if not context.selected_order_ids or not context.carrier:
        return answer(plan.clarification if plan and plan.clarification else "请选择订单，并补充承运商。")
    if plan and all(step.proposal is not None or step.status in {"completed", "cancelled"}
                    for step in plan.steps if step.kind == "dispatch"):
        return answer("请查看原发货提案并核对，再在界面明确确认。")
    if BATCH_TOOL in available:
        return call(BATCH_TOOL, {"order_ids": [str(identity) for identity in context.selected_order_ids],
                                 "carrier": context.carrier, "revision": context.revision})
    return answer("请提供真实承运商和真实运单号，再准备发货提案。")


class PortfolioDemoProvider:
    """Allowlisted local model substitute; it has no network or mutable global state."""

    def __init__(self) -> None:
        self._readonly = DeterministicDemoProvider()

    async def generate(self, request: ModelRequest) -> ModelResponse:
        from ecommerce_agent.portfolio.task_demo import task_demo

        dispatch = _dispatch_response(request)
        if dispatch is not None:
            return dispatch
        task = task_demo(request)
        if task is not None:
            return task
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
        message = request.messages[latest]
        assert isinstance(message, UserMessage)
        prompt = message.content.strip()
        if prompt in DEMO_PROMPTS:
            return await self._readonly.generate(request)
        buying = parse_purchase_intent(message.content) is not None
        plan = _BUY_PLAN if buying else _SCENES.get(prompt)
        if plan is None:
            return ModelAnswer(content=_SCOPE)
        transcript = tuple(request.messages[latest + 1 :])
        if len(transcript) % 2 or len(transcript) > len(plan) * 2:
            return ModelAnswer(content=_INVALID)
        completed = len(transcript) // 2
        try:
            for step in range(completed):
                call = transcript[step * 2]
                result = transcript[step * 2 + 1]
                if (
                    not isinstance(call, AssistantToolCallMessage)
                    or call.request.name != plan[step]
                    or call.request.tool_call_id != f"portfolio-{step}"
                    or not isinstance(result, ToolResultMessage)
                    or result.result.tool_name != plan[step]
                    or result.result.tool_call_id != f"portfolio-{step}"
                ):
                    return ModelAnswer(content=_BUY_UNAVAILABLE if buying else _INVALID)
                if isinstance(result.result, ToolFailure):
                    if buying and result.result.tool_name == "portfolio_buy_now":
                        return ModelAnswer(content=result.result.error.message)
                    return ModelAnswer(content=_BUY_UNAVAILABLE if buying else _INVALID)
            if completed == len(plan):
                if buying:
                    return ModelAnswer(content=PORTFOLIO_BUY_ANSWER)
                return ModelAnswer(
                    content={
                        PORTFOLIO_CART_PROMPT: "购物车修改提案已准备，请核对商品和最终数量后明确确认。",
                        PORTFOLIO_CATALOG_PROMPT: "商品价格修改提案已准备，请核对当前值与拟修改值。",
                        PORTFOLIO_DISPATCH_PROMPT: "模拟发货提案已准备，请核对订单、承运商和运单号。",
                    }[prompt]
                )
            arguments = _arguments(prompt, completed, transcript)
        except (KeyError, TypeError, ValueError):
            return ModelAnswer(content=_BUY_UNAVAILABLE if buying else _INVALID)
        return ModelToolCall(
            request=ToolCallRequest(
                tool_call_id=f"portfolio-{completed}",
                name=plan[completed],
                arguments=arguments,
            )
        )
