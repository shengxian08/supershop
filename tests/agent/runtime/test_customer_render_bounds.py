"""Final task rendering, not only model JSON, must obey the runtime limits."""

import json
from uuid import uuid4

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.presentation.models import MAX_PRESENTATION_BYTES
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry


def rendered(*, count: int, source: str = "", invalid_model: bool = False) -> AgentRunSuccess:
    items = [
        {
            "product_id": str(uuid4()),
            "sku": (f"SKU-{i:02}-" + "S" * 64)[:64],
            "name": ("🎧" if invalid_model else "长") * 200,
            "price_minor": 29900 + i,
            "currency": "CNY",
            "available": 2,
            "specifications": {
                "product_type": "headphones", "wearing_style": "over_ear",
                "weight_g": 210, "battery_hours": 32, "noise_cancelling": True,
                "use_cases": ["commute", "office", "sport", "travel", "home", "gaming"],
                "source": source,
            } if source else {},
        }
        for i in range(count)
    ]
    state = AgentRunState(run_id=uuid4(), user_message="比较耳机", task_mode="shopping")
    state.start_model_step()
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="search", name="search_products_filtered", arguments={}
        )
    )
    state.record_tool_call(call, "search", read_only=True)
    state.record_tool_result(
        ToolSuccess(
            tool_call_id="search",
            tool_name="search_products_filtered",
            output=to_json_object(
                {"items": items, "has_more": False, "observed_at": "2026-10-10T00:00:00Z"}
            ),
        )
    )
    raw = json.dumps(
        {
            "outcome": "answer",
            "content": "比较结果",
            "facts": [
                {"tool_call_id": "search", "path": f"items.{i}.price_minor", "value": 29900 + i}
                for i in range(min(count, 12))
            ],
        }
    )
    assert len(raw.encode()) < 4096
    if invalid_model:
        raw = "unverified model output"
    runtime = AgentRuntime(
        model_provider=ScriptedModelProvider(()),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(ToolRegistry(), ToolExecutorOptions(1, 65536)),
        options=AgentRuntimeOptions(4, 4, 10, 5, 4096),
    )
    result = runtime._success(state, ModelAnswer(content=raw))
    assert isinstance(result, AgentRunSuccess)
    return result


def test_omitted_large_product_block_cannot_prompt_viewing_nonexistent_cards() -> None:
    result = rendered(count=20, source="🎧" * 200, invalid_model=True)
    assert result.presentation is not None
    product_kinds = {"product_search", "product_comparison", "product_detail"}
    assert not any(block.kind in product_kinds for block in result.presentation.blocks)
    assert "下方卡片" not in result.answer
    assert "选定一款" not in result.answer
    tasks = [block for block in result.presentation.blocks if block.kind == "agent_task"]
    assert len(tasks) == 1
    task = tasks[0]
    assert "下方卡片" not in (task.data.summary or "")
    assert "选定一款" not in (task.data.summary or "")
    assert task.data.outcome == "unknown" and not task.data.facts


def test_generated_subjects_cannot_expand_final_answer_beyond_its_byte_limit() -> None:
    result = rendered(count=12)
    assert len(result.answer.encode()) <= 4096
    assert "卡片" in result.answer


def test_task_block_and_product_cards_fit_together_without_an_exception() -> None:
    result = rendered(count=20, source="合成资料" * 49)
    assert result.presentation is not None
    assert len(result.presentation.model_dump_json().encode()) <= MAX_PRESENTATION_BYTES
    assert result.presentation.truncated
    assert any(block.kind == "agent_task" for block in result.presentation.blocks)
