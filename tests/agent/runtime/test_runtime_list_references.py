# ruff: noqa: RUF001
"""Saved recommendation anchors and bounded read-only product ordinals."""

from dataclasses import replace

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.dialogue import FactReference, Recommendation
from ecommerce_agent.agent.models.interaction import UiContext, UiEntity
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS


def saved_recommendations() -> Presentation:
    return Presentation(
        blocks=(
            TaskOutcomeBlock(
                data=TaskOutcome(
                    task_mode="shopping",
                    outcome="verified",
                    intent="recommend",
                    recommendations=tuple(
                        Recommendation(
                            product_id=id_,
                            reason="公开商品信息",
                            fact_refs=(FactReference(tool_call_id="prior", path="name"),),
                        )
                        for id_ in IDS[:3]
                    ),
                )
            ),
        )
    )


@pytest.mark.parametrize("with_ui", (False, True))
@pytest.mark.parametrize(
    ("message", "expected_index"),
    (
        ("我想了解原清单第3件，请展开详情", 2),
        ("查看最初的清单第二款详情", 1),
        ("查看最开始清单第三款详情", 2),
        ("查看最初第三款详情", 2),
        ("查看最开始末位那款详情", 2),
        ("选之前推荐里排首位的那个，展示产品资料", 0),
        ("查看原清单末位那款详情", 2),
        ("查看原清单中间那款详情", 1),
        ("查看当前清单末位那款详情", 0),
        ("查看刚比较清单首位那款详情", 2),
        ("查看第二款详情", 0),
    ),
)
@pytest.mark.asyncio
async def test_detail_binds_saved_or_current_order(
    message: str,
    expected_index: int,
    with_ui: bool,
) -> None:
    expected = IDS[expected_index]
    displayed = (IDS[2], IDS[0])
    tool = StubTool(
        "get_product_detail",
        output={
            "product_id": str(expected),
            "sku": "ITEM",
            "name": "所指商品",
            "price_minor": 9900,
            "currency": "CNY",
            "available": 4,
            "description": "公开介绍",
        },
    )
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="detail",
                    name="get_product_detail",
                    arguments={"product_id": str(IDS[3]), "dialogue": {
                        "intent": "product_detail", "updates": {},
                        "evidence": {"selection": message} if message.startswith("选") else {},
                        **({"selection": "select"} if message.startswith("选") else {}),
                    }},
                )
            ),
            ModelAnswer(content='{"outcome":"unknown","content":"请选择商品"}'),
        ]
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message=message,
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        references=SessionReferences(candidate_product_ids=displayed, last_turn_intent="compare"),
        previous_recommendation=saved_recommendations(),
        ui_context=UiContext(
            page="agent", candidates=tuple(UiEntity(kind="product", id=id_) for id_ in displayed)
        )
        if with_ui
        else None,
    )
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert len(tool.calls) == 1 and tool.calls[0][1]["product_id"] == str(expected)
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.intent == "product_detail" and task.data.outcome == "verified"
    assert task.data.selected_product_id == (expected if message.startswith("选") else None)


@pytest.mark.parametrize(
    ("message", "truncated", "previous"),
    (
        ("查看当前清单中间那款详情", False, True),
        ("查看当前清单末位那款详情", True, True),
        ("查看原清单首位那款详情", False, False),
    ),
)
@pytest.mark.asyncio
async def test_ambiguous_relative_position_does_not_read_model_chosen_product(
    message: str,
    truncated: bool,
    previous: bool,
) -> None:
    tool = StubTool("get_product_detail")
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="detail",
                    name="get_product_detail",
                    arguments={"product_id": str(IDS[0]), "dialogue": {
                        "intent": "product_detail", "updates": {}, "evidence": {},
                    }},
                )
            ),
            ModelAnswer(content='{"outcome":"unknown","content":"请选择商品"}'),
        ]
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message=message,
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        references=SessionReferences(candidate_product_ids=IDS[:2], candidates_truncated=truncated),
        previous_recommendation=saved_recommendations() if previous else None,
    )
    assert isinstance(result, AgentRunSuccess) and not tool.calls
    assert result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.outcome == "needs_input" and not task.data.selected_product_id
