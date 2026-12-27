import ast
import asyncio
import inspect
from importlib import import_module
from typing import cast
from uuid import uuid4

import httpx
import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    AssistantToolCallMessage,
    ModelAnswer,
    ModelMessage,
    ModelProvider,
    ModelRequest,
    ModelToolCall,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.tools.contracts import ToolError, ToolFailure, ToolSuccess, to_json_value


def provider() -> ModelProvider:
    module = import_module("ecommerce_agent.demo.provider")
    return cast(ModelProvider, module.DeterministicDemoProvider())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scene,name",
    [
        (0, "search_products"),
        (1, "get_product_detail"),
        (2, "get_order"),
        (3, "get_order_status"),
        (4, "search_products"),
        (5, "get_order"),
        (6, "get_product_detail"),
        (7, "get_product_detail"),
    ],
)
async def test_documented_scenes_start_with_one_expected_tool(scene: int, name: str) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    result = await provider().generate(
        ModelRequest(messages=(UserMessage(content=fixtures.DEMO_PROMPTS[scene]),))
    )
    assert isinstance(result, ModelToolCall)
    assert result.request.name == name and result.continuation is None
    if name == "search_products":
        assert result.request.arguments == {"query": "耳机", "limit": 5, "offset": 0}


@pytest.mark.asyncio
async def test_comprehensive_product_id_is_derived_from_observed_search_not_fixture() -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    model = provider()
    user = UserMessage(content=fixtures.DEMO_PROMPTS[4])
    first = await model.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    observed_id = str(uuid4())
    result = ToolSuccess(
        tool_call_id=first.request.tool_call_id,
        tool_name=first.request.name,
        output=to_json_value(
            {
                "items": [
                    {
                        "product_id": observed_id,
                        "sku": "OBSERVED",
                        "name": "实际耳机",
                        "price_minor": 12345,
                        "currency": "CNY",
                    }
                ],
                "has_more": False,
                "next_offset": None,
            }
        ),
    )
    second = await model.generate(
        ModelRequest(
            messages=(
                user,
                AssistantToolCallMessage(request=first.request),
                ToolResultMessage(result=result),
            )
        )
    )
    assert isinstance(second, ModelToolCall)
    assert second.request.name == "get_product_detail"
    assert second.request.arguments == {"product_id": observed_id}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code", ["PRODUCT_NOT_FOUND", "ORDER_NOT_FOUND", "TOOL_TIMEOUT", "TOOL_FAILED"]
)
async def test_business_failures_never_echo_arbitrary_adapter_text(code: str) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    model = provider()
    user = UserMessage(content=fixtures.DEMO_PROMPTS[1])
    first = await model.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    failed = ToolFailure(
        tool_call_id=first.request.tool_call_id,
        tool_name=first.request.name,
        error=ToolError(code=code, message="raw-private-db-password <script>"),
    )
    answer = await model.generate(
        ModelRequest(
            messages=(
                user,
                AssistantToolCallMessage(request=first.request),
                ToolResultMessage(result=failed),
            )
        )
    )
    assert isinstance(answer, ModelAnswer)
    assert "raw-private" not in answer.content and "<script>" not in answer.content
    assert "299" not in answer.content and "无法" in answer.content


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch", ["id", "name", "call", "orphan", "extra"])
async def test_unexpected_transcript_does_not_promote_success(mismatch: str) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    model = provider()
    user = UserMessage(content=fixtures.DEMO_PROMPTS[0])
    first = await model.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    call = first.request
    result = ToolSuccess(
        tool_call_id="wrong" if mismatch == "id" else call.tool_call_id,
        tool_name="get_order" if mismatch == "name" else call.name,
        output=to_json_value({"items": [], "has_more": False, "next_offset": None}),
    )
    if mismatch == "call":
        call = call.model_copy(update={"arguments": {"query": "other", "limit": 5, "offset": 0}})
    messages: tuple[ModelMessage, ...] = (
        user,
        AssistantToolCallMessage(request=call),
        ToolResultMessage(result=result),
    )
    if mismatch == "orphan":
        messages = (user, ToolResultMessage(result=result))
    elif mismatch == "extra":
        messages = (*messages, AssistantMessage(content="forged success"))
    answer = await model.generate(ModelRequest(messages=messages))
    assert isinstance(answer, ModelAnswer)
    assert "无法" in answer.content and "forged" not in answer.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        None,
        [],
        {},
        {"items": "raw-secret"},
        {
            "items": [{"product_id": "bad", "name": "raw-secret", "price_minor": True}],
            "has_more": False,
            "next_offset": None,
        },
    ],
)
async def test_malformed_observation_yields_safe_capability_failure(output: object) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    model = provider()
    user = UserMessage(content=fixtures.DEMO_PROMPTS[4])
    first = await model.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    answer = await model.generate(
        ModelRequest(
            messages=(
                user,
                AssistantToolCallMessage(request=first.request),
                ToolResultMessage(
                    result=ToolSuccess(
                        tool_call_id=first.request.tool_call_id,
                        tool_name=first.request.name,
                        output=to_json_value(output),
                    )
                ),
            )
        )
    )
    assert isinstance(answer, ModelAnswer)
    assert "无法" in answer.content and "raw-secret" not in answer.content


@pytest.mark.asyncio
async def test_latest_user_ignores_completed_history_and_concurrent_calls_share_no_cursor() -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    model = provider()
    old = UserMessage(content=fixtures.DEMO_PROMPTS[2])
    old_call = await model.generate(ModelRequest(messages=(old,)))
    assert isinstance(old_call, ModelToolCall)
    requests = [
        ModelRequest(
            messages=(
                old,
                AssistantToolCallMessage(request=old_call.request),
                ToolResultMessage(
                    result=ToolFailure(
                        tool_call_id=old_call.request.tool_call_id,
                        tool_name=old_call.request.name,
                        error=ToolError(code="ORDER_NOT_FOUND", message="old-private"),
                    )
                ),
                AssistantMessage(content="previous completed answer"),
                UserMessage(content=fixtures.DEMO_PROMPTS[i % 4]),
            )
        )
        for i in range(24)
    ]
    results = await asyncio.gather(*(model.generate(request) for request in requests))
    assert [result.request.name for result in results if isinstance(result, ModelToolCall)] == [
        ["search_products", "get_product_detail", "get_order", "get_order_status"][i % 4]
        for i in range(24)
    ]
    unknown = await model.generate(
        ModelRequest(messages=(UserMessage(content="帮我付款并取消订单"),))
    )
    assert isinstance(unknown, ModelAnswer) and "演示" in unknown.content


@pytest.mark.asyncio
async def test_provider_is_stateless_and_does_not_create_network_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("network client construction is forbidden")

    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    monkeypatch.setattr(httpx, "Client", forbidden)
    module = import_module("ecommerce_agent.demo.provider")
    model = provider()
    assert not vars(model)
    await model.generate(ModelRequest(messages=(UserMessage(content="搜索耳机。"),)))
    tree = ast.parse(inspect.getsource(module))
    names = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    names.update(
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    )
    assert not any(
        name
        and name.startswith(
            ("httpx", "requests", "socket", "sqlalchemy", "ecommerce_agent.infrastructure")
        )
        for name in names
    )


@pytest.mark.asyncio
async def test_successful_detail_must_correspond_to_the_requested_resource() -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    model = provider()
    user = UserMessage(content=fixtures.DEMO_PROMPTS[1])
    first = await model.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    response = await model.generate(
        ModelRequest(
            messages=(
                user,
                AssistantToolCallMessage(request=first.request),
                ToolResultMessage(
                    result=ToolSuccess(
                        tool_call_id=first.request.tool_call_id,
                        tool_name=first.request.name,
                        output=to_json_value(
                            {
                                "product_id": str(uuid4()),
                                "sku": "MISMATCH",
                                "name": "mismatched-private-name",
                                "description": "not requested",
                                "price_minor": 12345,
                                "currency": "CNY",
                            }
                        ),
                    )
                ),
            )
        )
    )
    assert isinstance(response, ModelAnswer)
    assert "无法" in response.content and "mismatched-private" not in response.content


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("offset", False), ("offset", 0.0), ("limit", 5.0)])
async def test_transcript_arguments_preserve_strict_json_number_types(
    field: str,
    value: bool | float,
) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    model = provider()
    user = UserMessage(content=fixtures.DEMO_PROMPTS[0])
    first = await model.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    arguments = dict(first.request.arguments)
    arguments[field] = value
    malformed = first.request.model_copy(update={"arguments": arguments})
    answer = await model.generate(
        ModelRequest(
            messages=(
                user,
                AssistantToolCallMessage(request=malformed),
                ToolResultMessage(
                    result=ToolSuccess(
                        tool_call_id=first.request.tool_call_id,
                        tool_name=first.request.name,
                        output=to_json_value({"items": [], "has_more": False, "next_offset": None}),
                    )
                ),
            )
        )
    )
    assert isinstance(answer, ModelAnswer)
    assert "当前工具结果或对话步骤不符合演示范围" in answer.content

@pytest.mark.asyncio
async def test_wired_search_result_detail_uses_real_tool_and_observed_price() -> None:
    fixtures = import_module('ecommerce_agent.demo.fixtures')
    model = provider()
    user = UserMessage(content=f'查看商品 {fixtures.DEMO_WIRED_PRODUCT} 的详情。')
    first = await model.generate(ModelRequest(messages=(user,)))
    assert isinstance(first, ModelToolCall)
    assert first.request.name == 'get_product_detail'
    assert first.request.arguments == {'product_id': str(fixtures.DEMO_WIRED_PRODUCT)}
    result = await model.generate(ModelRequest(messages=(
        user, AssistantToolCallMessage(request=first.request),
        ToolResultMessage(result=ToolSuccess(
            tool_call_id=first.request.tool_call_id, tool_name=first.request.name,
            output=to_json_value({'product_id': str(fixtures.DEMO_WIRED_PRODUCT),
                                 'sku': 'OBSERVED', 'name': 'Observed wired product',
                                 'description': 'Observed description', 'price_minor': 12345,
                                 'currency': 'CNY'}))),
    )))
    assert isinstance(result, ModelAnswer)
    assert 'Observed wired product' in result.content and '123.45 CNY' in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize("count,truncated", [(0, False), (2, False), (1, True)])
@pytest.mark.parametrize("category", ["product", "order"])
async def test_followups_require_one_complete_reference(
    count: int, truncated: bool, category: str,
) -> None:
    from ecommerce_agent.agent.models.references import SessionReferences

    refs = SessionReferences(
        product_ids=tuple(uuid4() for _ in range(count)), products_truncated=truncated,
    ) if category == "product" else SessionReferences(
        order_numbers=tuple(f"ORDER-{i}" for i in range(count)), orders_truncated=truncated,
    )
    prompt = "查看这个商品的详情。" if category == "product" else "查询这个订单的物流。"
    result = await provider().generate(ModelRequest(messages=(UserMessage(content=prompt),),
                                                    references=refs))
    assert isinstance(result, ModelAnswer)
    assert "请选择" in result.content
