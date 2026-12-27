# ruff: noqa: RUF001
import json
from collections.abc import Mapping

import pytest
from pydantic import BaseModel

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    to_json_object,
)
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.fakes.tools import StubTool


class ProductOutput(BaseModel):
    items: list[dict[str, object]] = [
        {
            "product_id": "2fe8b1fe-54b2-513c-beba-b6a9cccd9346",
            "name": "桌面机械键盘",
            "sku": "KEY",
            "price_minor": 39900,
            "currency": "CNY",
            "available": 24,
        }
    ]
    has_more: bool = False


class Search(StubTool):
    def __init__(self) -> None:
        super().__init__("search_products_filtered")

    @property
    def definition(self) -> ToolDefinition:
        return super().definition.model_copy(update={"read_only": True})

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        self.calls.append((context, dict(arguments)))
        return ProductOutput()


class Detail(Search):
    def __init__(self) -> None:
        StubTool.__init__(self, "get_product_detail")

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        self.calls.append((context, dict(arguments)))
        return DetailOutput()


class DetailOutput(BaseModel):
    product_id: str = "2fe8b1fe-54b2-513c-beba-b6a9cccd9346"
    name: str = "桌面机械键盘"
    sku: str = "KEY"
    price_minor: int = 39900
    currency: str = "CNY"
    available: int = 24
    description: str = "公开介绍"


@pytest.mark.asyncio
async def test_explicit_detail_completes_after_one_current_read() -> None:
    detail = Detail()
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="detail",
                    name="get_product_detail",
                    arguments={"product_id": "2fe8b1fe-54b2-513c-beba-b6a9cccd9346"},
                )
            )
        ]
    )
    result = await runtime(provider, detail).run(
        run_id=RUN_ID,
        user_message="查看商品 2fe8b1fe-54b2-513c-beba-b6a9cccd9346 的详情。",
        tool_context=TOOL_CONTEXT,
        task_mode="shopping",
    )
    assert (
        isinstance(result, AgentRunSuccess) and result.tool_calls == 1 and result.model_steps == 1
    )
    assert "当前详情" in result.answer


@pytest.mark.asyncio
async def test_bad_optional_metadata_does_not_block_an_explicit_readonly_detail() -> None:
    detail = Detail()
    message = "查看商品 2fe8b1fe-54b2-513c-beba-b6a9cccd9346 的详情。"
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="detail",
                    name="get_product_detail",
                    arguments={
                        "product_id": "2fe8b1fe-54b2-513c-beba-b6a9cccd9346",
                        "dialogue": {
                            "updates": {"currency": "CNY"},
                            "evidence": {"currency": message},
                        },
                    },
                )
            )
        ]
    )
    result = await runtime(provider, detail).run(
        run_id=RUN_ID, user_message=message, tool_context=TOOL_CONTEXT, task_mode="shopping"
    )
    assert isinstance(result, AgentRunSuccess) and result.tool_calls == 1 and len(detail.calls) == 1
    assert "dialogue" not in detail.calls[0][1]


class OrdersOutput(BaseModel):
    items: list[dict[str, object]] = [{"order_no": "ORDER-1"}, {"order_no": "ORDER-2"}]
    has_more: bool = False


class Orders(Search):
    def __init__(self) -> None:
        StubTool.__init__(self, "list_customer_orders")

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        self.calls.append((context, dict(arguments)))
        return OrdersOutput()


@pytest.mark.asyncio
async def test_aftersale_request_requires_selection_before_reading_a_model_chosen_order() -> None:
    orders, status = Orders(), StubTool("get_order_status")
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="orders", name="list_customer_orders", arguments={}
                )
            ),
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="status",
                    name="get_order_status",
                    arguments={"order_no": "ORDER-1"},
                )
            ),
            answer(),
        ]
    )
    result = await runtime(provider, orders, status).run(
        run_id=RUN_ID,
        user_message="帮我申请售后",
        tool_context=TOOL_CONTEXT,
        task_mode="aftersales",
    )
    assert isinstance(result, AgentRunSuccess) and "选择您要处理的订单" in result.answer
    assert not status.calls and result.tool_calls == 1


@pytest.mark.asyncio
async def test_invalid_optional_dialogue_does_not_block_a_constrained_read() -> None:
    search = Search()
    provider = ScriptedModelProvider(
        [query("q", query="键盘", dialogue={"intent": "shopping"}), answer()]
    )
    result = await runtime(provider, search).run(
        run_id=RUN_ID,
        user_message="推荐一个键盘，预算500元",
        tool_context=TOOL_CONTEXT,
        task_mode="shopping",
    )
    assert isinstance(result, AgentRunSuccess) and len(search.calls) == 1
    assert search.calls[0][1]["max_price_minor"] == 50000


@pytest.mark.asyncio
async def test_plain_catalog_browse_finishes_after_one_successful_query() -> None:
    search = Search()
    provider = ScriptedModelProvider([query("q", query="商品", limit=10)])
    result = await runtime(provider, search).run(
        run_id=RUN_ID, user_message="查看在售商品", tool_context=TOOL_CONTEXT, task_mode="shopping"
    )
    assert isinstance(result, AgentRunSuccess) and result.tool_calls == 1


def query(id_: str, **args: object) -> ModelToolCall:
    return ModelToolCall(
        request=ToolCallRequest(
            tool_call_id=id_, name="search_products_filtered", arguments=to_json_object(args)
        )
    )


def answer() -> ModelAnswer:
    return ModelAnswer(
        content=json.dumps({"outcome": "answer", "content": "some text", "facts": []})
    )


@pytest.mark.asyncio
async def test_runtime_browse_recovers_irrelevant_clarification_before_returning() -> None:
    search = Search()
    provider = ScriptedModelProvider(
        [
            ModelAnswer(
                content=json.dumps(
                    {
                        "outcome": "needs_input",
                        "content": "入耳还是头戴？",
                        "clarification_fields": ["wearing_style"],
                    }
                )
            ),
            query("q", query="耳机"),
            answer(),
        ]
    )
    result = await runtime(provider, search).run(
        run_id=RUN_ID, user_message="查看在售商品", tool_context=TOOL_CONTEXT, task_mode="shopping"
    )
    assert (
        isinstance(result, AgentRunSuccess)
        and "在售商品" in result.answer
        and "入耳" not in result.answer
    )
    assert len(search.calls) == 1 and search.calls[0][1]["query"] == ""


@pytest.mark.asyncio
async def test_runtime_applies_conditions_and_strips_metadata_before_domain_call() -> None:
    search = Search()
    provider = ScriptedModelProvider(
        [query("q", query="耳机", dialogue={"intent": "recommend"}), answer()]
    )
    await runtime(provider, search).run(
        run_id=RUN_ID,
        user_message="推荐一款",
        tool_context=TOOL_CONTEXT,
        task_mode="shopping",
        references=SessionReferences(
            selected_constraints={
                "wearing_style": "in_ear",
                "product_type": "headphones",
                "max_price_minor": 30000,
                "currency": "CNY",
            }
        ),
    )
    assert search.calls[0][1]["wearing_style"] == "in_ear"
    assert "dialogue" not in search.calls[0][1]


@pytest.mark.asyncio
async def test_equal_read_queries_reuse_observation_with_new_call_identity() -> None:
    search = Search()
    provider = ScriptedModelProvider(
        [query("q1", query="键盘"), query("q2", query="keyboard"), answer()]
    )
    result = await runtime(provider, search).run(
        run_id=RUN_ID, user_message="推荐一款键盘", tool_context=TOOL_CONTEXT, task_mode="shopping"
    )
    assert isinstance(result, AgentRunSuccess) and len(search.calls) == 1
    assert "推荐" in result.answer
