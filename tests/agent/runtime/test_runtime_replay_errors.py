# ruff: noqa: RUF001
"""Scripted regressions for development replay terminal failures; no model network calls."""

import json
from dataclasses import replace
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, SystemMessage
from ecommerce_agent.agent.models.dialogue import FactReference, Recommendation
from ecommerce_agent.agent.models.interaction import UiContext, UiEntity
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import SHOPPING_V2_INSTRUCTIONS
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue, ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_dialogue_runtime import Search
from tests.agent.runtime.test_dialogue_runtime import query as legacy_query
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, answer, observation


def semantic(intent: str = "recommend") -> dict[str, JsonValue]:
    return {"intent": intent, "updates": {}, "evidence": {}}


def query(call_id: str, **arguments: object) -> ModelToolCall:
    arguments.setdefault("dialogue", semantic())
    return legacy_query(call_id, **arguments)


@pytest.mark.asyncio
async def test_repeated_rejected_search_returns_bounded_unknown_with_exclusions() -> None:
    search = Search()
    provider = ScriptedModelProvider([query("q1", unsupported=True), query("q2", unsupported=True)])
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="不要耳机，继续按200元以内推荐三件",
        tool_context=TOOL_CONTEXT,
        task_mode="shopping",
        references=SessionReferences(
            selected_task="shopping",
            selected_constraints={"currency": "CNY", "max_price_minor": 20000},
        ),
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == 2 and result.tool_calls == 0
    assert not search.calls
    assert "查询没有成功" in result.answer and result.presentation is not None
    task = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.data.outcome == "unknown" and not task.data.recommendations
    assert task.data.constraints["max_price_minor"] == 20000
    assert task.data.constraints["currency"] == "CNY"


@pytest.mark.parametrize("v2", (True, False))
def test_terminal_result_normalizes_legacy_tuple_constraints(v2: bool) -> None:
    state = AgentRunState(
        run_id=RUN_ID, user_message="推荐一款", task_mode="shopping", shopping_v2=v2
    )
    state.dialogue = DialogueDecision("推荐一款", "shopping", SessionReferences(), shopping_v2=v2)
    state.dialogue.constraints["exclude_terms"] = ("耳机",)
    state.start_model_step()
    agent = runtime(ScriptedModelProvider([]), Search())
    result = agent._success(
        state, ModelAnswer(content='{"outcome":"unknown","content":"无法确认"}')
    )
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.constraints["exclude_terms"] == ["耳机"]


@pytest.mark.parametrize("with_ui", (False, True))
@pytest.mark.parametrize("original", (False, True))
@pytest.mark.asyncio
async def test_original_ordinal_after_comparison_uses_recommendation_order(
    with_ui: bool, original: bool
) -> None:
    first, second, third = IDS[:3]
    chosen = second if original else third
    tool = StubTool(
        "get_product_detail",
        output={
            "product_id": str(chosen),
            "name": "已选商品",
            "sku": "CHOSEN",
            "currency": "CNY",
            "price_minor": 9900,
            "available": 1,
            "description": "公开介绍",
        },
    )
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="detail",
                    name="get_product_detail",
                    arguments={"product_id": str(third), "dialogue": {
                        **semantic("product_detail"), "selection": "select",
                        "evidence_source": "current_user_message",
                    }},
                )
            )
        ]
    )
    previous = Presentation(
        blocks=(
            TaskOutcomeBlock(
                data=TaskOutcome(
                    task_mode="shopping",
                    outcome="verified",
                    intent="recommend",
                    recommendations=tuple(
                        Recommendation(
                            product_id=id_,
                            reason="公开介绍支持",
                            fact_refs=(FactReference(tool_call_id="prior", path="description"),),
                        )
                        for id_ in (first, second, third)
                    ),
                )
            ),
        )
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message=(
            "我选刚才三款里的第二款，先查看详情" if original else "我选第二款，先查看详情"
        ),
        tool_context=TOOL_CONTEXT,
        task_mode="shopping",
        references=SessionReferences(
            candidate_product_ids=(first, third), last_turn_intent="compare"
        ),
        previous_recommendation=previous,
        ui_context=UiContext(
            page="agent",
            candidates=tuple(UiEntity(kind="product", id=id_) for id_ in (first, third)),
        )
        if with_ui
        else None,
    )
    assert isinstance(result, AgentRunSuccess)
    assert tool.calls[0][1]["product_id"] == str(chosen)


@pytest.mark.parametrize("v2", (False, True))
@pytest.mark.asyncio
async def test_authorized_cart_handoff_keeps_legacy_business_contract(v2: bool) -> None:
    product = IDS[0]
    tool = StubTool("propose_cart_change", output={"proposal_id": str(IDS[1]), "status": "pending"})
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="cart",
                    name="propose_cart_change",
                    arguments={"product_id": str(product), "quantity": 1, "operation": "add"},
                )
            ),
            ModelAnswer(
                content='{"outcome":"needs_confirmation","content":"请确认购物车提案。","facts":[]}'
            ),
        ]
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=v2)
    result = await agent.run(
        run_id=RUN_ID,
        user_message=f"把商品 {product} 加入购物车",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess) and len(tool.calls) == 1
    assert all(
        isinstance(request.messages[0], SystemMessage)
        and SHOPPING_V2_INSTRUCTIONS not in request.messages[0].content
        for request in provider.requests
    )


@pytest.mark.asyncio
async def test_invalid_optional_metadata_cannot_authorize_a_cart_mutation() -> None:
    tool = StubTool("propose_cart_change")
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="blocked",
                    name="propose_cart_change",
                    arguments={
                        "product_id": str(IDS[0]),
                        "dialogue": {"intent": "shopping"},
                        "interaction": {},
                    },
                )
            ),
            ModelAnswer(content=json.dumps({"outcome": "unknown", "content": "缺少商品依据",
                                           "dialogue": semantic("recommend")})),
        ]
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="推荐一款商品，先不要加入购物车",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess)
    assert not tool.calls


@pytest.mark.asyncio
async def test_bad_metadata_is_corrected_before_budget_and_exclusion_read() -> None:
    tool = Search()
    provider = ScriptedModelProvider(
        [
            query("q", query="", dialogue={"intent": "shopping"}),
            query("corrected", query="", dialogue={
                "intent": "recommend",
                "updates": {"max_price_minor": 20000, "currency": "CNY", "exclude_terms": ["耳机"]},
                "evidence": {"max_price_minor": "200元以内", "currency": "200元",
                             "exclude_terms": "不要耳机"},
            }),
            ModelAnswer(content='{"outcome":"unknown","content":"没有足够依据推荐"}'),
        ]
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="不要耳机，继续按200元以内推荐三件",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess) and len(tool.calls) == 1
    assert tool.calls[0][1]["max_price_minor"] == 20000
    assert tool.calls[0][1]["exclude_terms"] == ("耳机",)


@pytest.mark.asyncio
async def test_invalid_shopping_answer_repairs_once_without_new_query() -> None:
    tool = Search()
    provider = ScriptedModelProvider(
        [
            query("q"),
            ModelAnswer(content="无事实引用的推荐"),
            ModelAnswer(content="依然无事实引用"),
        ]
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID, user_message="推荐一款商品", task_mode="shopping", tool_context=TOOL_CONTEXT
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == 3 and result.tool_calls == 1 and len(tool.calls) == 1
    assert provider.requests[-1].tools == ()
    assert result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.outcome == "unknown" and not task.data.recommendations


@pytest.mark.parametrize("bad_metadata", (False, True))
@pytest.mark.asyncio
async def test_partial_replacement_can_read_retained_products(bad_metadata: bool) -> None:
    tool = StubTool(
        "get_product_detail",
        output={
            "product_id": str(IDS[0]),
            "name": "已选商品",
            "sku": "CHOSEN",
            "currency": "CNY",
            "price_minor": 9900,
            "available": 1,
            "description": "公开介绍",
        },
    )
    provider = ScriptedModelProvider(
        [
            *([ModelToolCall(request=ToolCallRequest(
                tool_call_id="invalid", name="get_product_detail",
                arguments={"product_id": str(IDS[0]), "dialogue": {"intent": "shopping"}},
            ))] if bad_metadata else []),
            *(
                ModelToolCall(
                    request=ToolCallRequest(
                        tool_call_id=f"detail-{index}",
                        name="get_product_detail",
                        arguments={
                            "product_id": str(IDS[index]),
                            "interaction": {},
                            "dialogue": semantic("revise_recommendation"),
                        },
                    )
                )
                for index in (0, 2)
            ),
            ModelAnswer(content='{"outcome":"unknown","content":"尚未找到替代商品"}'),
        ]
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="只换掉第二款，其他保持不变",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        references=SessionReferences(candidate_product_ids=IDS[:3]),
    )
    assert isinstance(result, AgentRunSuccess)
    assert [call[1]["product_id"] for call in tool.calls] == [str(IDS[0]), str(IDS[2])]


@pytest.mark.parametrize("fenced", (False, True))
@pytest.mark.parametrize("tool_metadata", (False, True))
@pytest.mark.asyncio
async def test_implicit_explanation_intent_uses_saved_evidence_without_query(
    tool_metadata: bool,
    fenced: bool,
) -> None:
    _, previous = verify_shopping_answer(
        answer(),
        (observation(),),
        intent="recommend",
        constraints={},
        run_id=RUN_ID,
    )
    explanation = ModelAnswer(
        content=json.dumps(
            {
                "outcome": "answer",
                "intent": "explain_recommendation",
                "dialogue": semantic("explain_recommendation"),
                "content": "上次根据公开的桌面工作介绍作出选择。",
                "recommendations": [item.model_copy(update={
                    'reason': '上次根据公开的桌面工作介绍作出选择。',
                }).model_dump(mode='json') for item in previous.data.recommendations],
            },
            ensure_ascii=False,
        )
    )
    if fenced:
        explanation = ModelAnswer(content="```json\n" + explanation.content + "\n```")
    provider = ScriptedModelProvider(
        [
            *(
                [query("unneeded", dialogue=semantic("explain_recommendation"))]
                if tool_metadata
                else []
            ),
            explanation,
        ]
    )
    tool = Search()
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="这几个能怎么改善我的日常？",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        previous_recommendation=Presentation(blocks=(previous,)),
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == (2 if tool_metadata else 1)
    assert result.tool_calls == 0 and not tool.calls
    assert "桌面工作" in result.answer
    assert result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.intent == "explain_recommendation"
    if tool_metadata:
        assert provider.requests[-1].tools == ()


@pytest.mark.parametrize("claimed_intent", ("explain_recommendation", "product_detail"))
@pytest.mark.asyncio
async def test_final_answer_intent_cannot_downgrade_explicit_constrained_recommendation(
    claimed_intent: str,
) -> None:
    unverified = ModelAnswer(
        content=json.dumps(
            {
                "outcome": "unknown",
                "intent": claimed_intent,
                "dialogue": {
                    "intent": "recommend", "updates": {"max_price_minor": 20000, "currency": "CNY"},
                    "evidence": {"max_price_minor": "200元以内", "currency": "200元"},
                },
                "content": "没有足够依据推荐。",
            },
            ensure_ascii=False,
        )
    )
    provider = ScriptedModelProvider([unverified, query("q"), unverified])
    tool = Search()
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="推荐三款200元以内的商品",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess) and len(tool.calls) == 1
    assert tool.calls[0][1]["max_price_minor"] == 20000
    assert result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.intent == "recommend" and task.data.outcome == "unknown"


@pytest.mark.asyncio
async def test_unresolved_third_product_cannot_use_search_or_cart_as_details() -> None:
    search = Search()
    cart = StubTool(
        "get_cart",
        output={
            "items": (
                {
                    "product_id": str(IDS[1]),
                    "name": "无关扩香器",
                    "sku": "DIFFUSER",
                    "unit_price_minor": 14900,
                    "currency": "CNY",
                    "quantity": 1,
                    "available_quantity": 4,
                },
            )
        },
    )
    provider = ScriptedModelProvider(
        [
            query("search", query="耳机", dialogue=semantic("product_detail")),
            ModelToolCall(
                request=ToolCallRequest(tool_call_id="cart", name="get_cart", arguments={})
            ),
            ModelAnswer(content='{"outcome":"answer","content":"第三款是无关扩香器。","facts":[]}'),
        ]
    )
    agent = runtime(provider, search, cart)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="看现在推荐列表第三款的详细信息",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        references=SessionReferences(candidate_product_ids=IDS[:2]),
    )
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.intent == "product_detail"
    assert task.data.outcome in {"needs_input", "unknown"}
    assert not task.data.facts and not task.data.selected_product_id
    assert "无关扩香器" not in result.answer and "桌面机械键盘" not in result.answer
    assert all(block.kind == "agent_task" for block in result.presentation.blocks)
    assert "选择" in result.answer or "哪一款" in result.answer


@pytest.mark.asyncio
async def test_detail_requires_successful_read_for_resolved_product() -> None:
    selected = IDS[0]
    wrong = IDS[1]
    detail = StubTool(
        "get_product_detail",
        output={
            "product_id": str(wrong),
            "name": "无关扩香器",
            "sku": "DIFFUSER",
            "price_minor": 14900,
            "currency": "CNY",
            "available": 4,
            "description": "无关商品介绍",
        },
    )
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="detail",
                    name="get_product_detail",
                    arguments={"product_id": str(selected), "dialogue": semantic("product_detail")},
                )
            )
        ]
    )
    agent = runtime(provider, detail)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="查看第一款商品详情",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        references=SessionReferences(candidate_product_ids=(selected, wrong)),
    )
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.outcome in {"needs_input", "unknown"} and not task.data.facts
    assert "无关扩香器" not in result.answer
    assert all(block.kind == "agent_task" for block in result.presentation.blocks)


@pytest.mark.parametrize("by_name", (False, True))
@pytest.mark.asyncio
async def test_current_matching_detail_keeps_only_detail_evidence(by_name: bool) -> None:
    selected = IDS[0]
    detail = StubTool(
        "get_product_detail",
        output={
            "product_id": str(selected),
            "name": "随行保温杯",
            "sku": "CUP",
            "price_minor": 9900,
            "currency": "CNY",
            "available": 4,
            "description": "日常携带",
        },
    )
    search = Search()
    provider = ScriptedModelProvider(
        [
            query("search", dialogue=semantic("product_detail")),
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="detail",
                    name="get_product_detail",
                    arguments={"product_id": str(selected)},
                )
            ),
        ]
    )
    agent = runtime(provider, search, detail)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="查看随行保温杯详情" if by_name else "查看第一款商品详情",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        references=SessionReferences()
        if by_name
        else SessionReferences(candidate_product_ids=(selected,)),
    )
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.outcome == "verified" and task.data.facts
    assert all(fact.tool_name == "get_product_detail" for fact in task.data.facts)
    assert "随行保温杯" in result.answer and "桌面机械键盘" not in result.answer
    assert {block.kind for block in result.presentation.blocks} == {"product_detail", "agent_task"}


@pytest.mark.asyncio
async def test_stale_dialogue_metadata_requires_correction_before_scoped_search() -> None:
    provider = ScriptedModelProvider(
        [
            query(
                "q",
                query="",
                interaction={"goals": [{"kind": "search", "evidence": "推荐"}]},
                dialogue={
                    "updates": {"use_case": "office"},
                    "evidence": {"use_case": "之前说过办公"},
                },
            ),
            query("corrected", query="", dialogue={
                "intent": "recommend", "updates": {"max_price_minor": 20000, "currency": "CNY"},
                "evidence": {"max_price_minor": "200元以内", "currency": "200元"},
            }),
            ModelAnswer(content='{"outcome":"unknown","content":"没有足够依据推荐"}'),
        ]
    )
    tool = Search()
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="推荐三款200元以内的商品",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess)
    assert len(tool.calls) == 1
    arguments = tool.calls[0][1]
    assert arguments["max_price_minor"] == 20000
    assert "interaction" not in arguments and "dialogue" not in arguments
    assert "use_case" not in arguments


def test_large_candidate_pool_preserves_three_chosen_cards_in_model_order() -> None:
    ids = tuple(UUID(f"d6000000-0000-4000-8000-{n:012}") for n in range(20))
    rows = [
        {
            "product_id": str(id_),
            "sku": f"SKU-{index}",
            "name": f"商品{index}" + "测" * 100,
            "description": "适合日常携带。",
            "price_minor": 9900,
            "currency": "CNY",
            "available": 4,
            "specifications": {"product_type": "bag", "source": "说明" * 100},
            "images": [{"asset_id": str(id_), "alt": "商品" * 100}],
        }
        for index, id_ in enumerate(ids)
    ]
    observed = ToolSuccess(
        tool_call_id="pool",
        tool_name="search_products_filtered",
        output=to_json_object({"items": rows, "has_more": False}),
    )
    unselected = project_results((observed,))
    assert unselected is not None and unselected.truncated and not unselected.blocks
    chosen = (19, 7, 0)
    final = ModelAnswer(
        content=json.dumps(
            {
                "outcome": "answer",
                "content": "按公开资料提供候选。",
                "recommendations": [
                    {
                        "product_id": str(ids[index]),
                        "reason": "公开介绍适合日常携带。",
                        "fact_refs": [
                            {"tool_call_id": "pool", "path": f"items.{index}.description"}
                        ],
                    }
                    for index in chosen
                ],
            },
            ensure_ascii=False,
        )
    )
    state = AgentRunState(
        run_id=RUN_ID, user_message="推荐三款", task_mode="shopping", shopping_v2=True
    )
    state.dialogue = DialogueDecision(
        state.user_message, "shopping", SessionReferences(), shopping_v2=True
    )
    state.start_model_step()
    state.record_tool_call(query("pool"), "pool", read_only=True)
    state.record_tool_result(observed)
    agent = runtime(ScriptedModelProvider([]), Search())
    _, verified = verify_shopping_answer(
        final.content,
        (observed,),
        intent="recommend",
        constraints={},
        user_message="推荐三款",
        run_id=RUN_ID,
    )
    assert verified.data.outcome == "verified", verified.data.issues
    result = agent._success(state, final)
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.outcome == "verified" and len(task.data.recommendations) == 3
    cards = [
        row
        for block in result.presentation.blocks
        if isinstance(block, ProductSearchBlock)
        for row in block.data.items
    ]
    assert [row.product_id for row in cards] == [ids[index] for index in chosen]
