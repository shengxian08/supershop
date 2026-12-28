"""General policy questions use current published text without starting a return."""

# ruff: noqa: RUF001

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.task_results import verify_task_answer
from ecommerce_agent.commerce.agent_aftersales import PolicyResults, PolicySearch
from ecommerce_agent.tools.adapters.task_query import TaskQueryTool
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_order_query_table import OwnOrders
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.fakes.tools import StubTool


@pytest.mark.asyncio
async def test_policy_question_offers_only_policy_search_and_never_prompts_for_an_order() -> None:
    message = "请问在哪里申请退货？"
    provider = ScriptedModelProvider([
        ModelToolCall(request=ToolCallRequest(
            tool_call_id="policy", name="search_policy",
            arguments={"query": "退货", "dialogue": {
                "intent": "policy_query", "evidence": {"intent": message},
            }},
        )),
        ModelAnswer(content=json.dumps({
            "outcome": "needs_input", "content": "请选择订单", "clarification_fields": ["order"],
        })),
    ])
    search = AsyncMock(return_value=PolicyResults(items=(), observed_at=datetime.now(UTC)))
    result = await runtime(
        provider, TaskQueryTool("search_policy", "Find policies", PolicySearch, search),
        OwnOrders(), StubTool("prepare_aftersales_request"),
    ).run(run_id=RUN_ID, user_message=message, tool_context=TOOL_CONTEXT, task_mode="aftersales")
    assert isinstance(result, AgentRunSuccess)
    assert [tool.name for tool in provider.requests[0].tools] == ["search_policy"]
    search.assert_awaited_once_with(TOOL_CONTEXT.actor, PolicySearch(query="退货"))
    assert "政策原文" in result.answer and "订单" not in result.answer


def test_only_cited_policy_rows_are_quoted_and_order_facts_are_excluded() -> None:
    policy = ToolSuccess(tool_call_id="policy", tool_name="search_policy", output=to_json_object({
        "items": [{"text": "其他政策"}, {"title": "退货政策", "text": "商品须完好。"}],
    }))
    order = ToolSuccess(tool_call_id="order", tool_name="get_order", output={"status": "paid"})
    content = json.dumps({"outcome": "answer", "content": "无条件退货", "facts": [
        {"tool_call_id": "policy", "path": "items.1.title", "value": "退货政策"},
        {"tool_call_id": "order", "path": "status", "value": "paid"},
    ]})
    text, block = verify_task_answer("aftersales", content, (order, policy), intent="policy_query")
    assert "商品须完好。" in text and "其他政策" not in text and "无条件" not in text
    assert [fact.tool_name for fact in block.data.facts] == ["search_policy"]


def test_empty_policy_search_does_not_start_an_application() -> None:
    policy = ToolSuccess(
        tool_call_id="policy", tool_name="search_policy", output=to_json_object({"items": []}),
    )
    text, block = verify_task_answer(
        "aftersales", '{"outcome":"unknown","content":"30天内可退"}', (policy,),
        intent="policy_query",
    )
    assert block.data.outcome == "unknown" and not block.data.clarification_fields
    assert "政策原文" in text and "订单" not in text and "30天" not in text


def test_policy_question_does_not_override_subsequent_application_or_tracking() -> None:
    previous = SessionReferences(last_turn_intent="policy_query")
    assert DialogueDecision("帮我申请退货", "aftersales", previous).intent == "aftersale_request"
    assert DialogueDecision("退货物流到哪里了", "aftersales", previous).intent == "tracking"
