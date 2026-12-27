# ruff: noqa: RUF001
"""First structured decisions govern V2 reads and final answers."""

import json
from dataclasses import replace

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunResult, AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.presentation.models import Presentation, ProductComparisonBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_runtime_identity_v11 import detail_output
from tests.agent.runtime.test_runtime_list_references import saved_recommendations
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS


def metadata(intent: str, **extra: object) -> dict[str, object]:
    return {"intent": intent, "updates": {}, "evidence": {}, **extra}


def call(name: str, id_: str, arguments: dict[str, object]) -> ModelToolCall:
    return ModelToolCall(request=ToolCallRequest(
        tool_call_id=id_, name=name, arguments=to_json_object(arguments),
    ))


def final(intent: str, **extra: object) -> ModelAnswer:
    return ModelAnswer(content=json.dumps({
        "outcome": "unknown", "content": "现有资料未提供核验依据。",
        "dialogue": metadata(intent), **extra,
    }, ensure_ascii=False))


async def run(
    provider: ScriptedModelProvider, *tools: StubTool, message: str,
    references: SessionReferences = EMPTY_REFERENCES,
    previous_recommendation: Presentation | None = None,
) -> AgentRunResult:
    agent = runtime(provider, *tools)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    return await agent.run(run_id=RUN_ID, user_message=message, task_mode="shopping",
                           tool_context=TOOL_CONTEXT, references=references,
                           previous_recommendation=previous_recommendation)


@pytest.mark.asyncio
async def test_why_shaped_revision_has_read_tools_before_semantic_confirmation() -> None:
    search = StubTool("search_products_filtered", output={"items": (), "has_more": False})
    provider = ScriptedModelProvider([
        call(search.definition.name, "search", {"dialogue": metadata("revise_recommendation")}),
        final("revise_recommendation"),
    ])
    result = await run(provider, search, message="再补成三样，每样带选择依据")
    assert isinstance(result, AgentRunSuccess)
    assert search.calls and provider.requests[0].tools


@pytest.mark.asyncio
async def test_missing_first_metadata_is_corrected_before_any_read_executes() -> None:
    search = StubTool("search_products_filtered", output={"items": (), "has_more": False})
    provider = ScriptedModelProvider([
        call(search.definition.name, "missing", {"query": "键盘"}),
        call(search.definition.name, "valid", {"dialogue": metadata("browse_catalog")}),
    ])
    result = await run(provider, search, message="浏览商品")
    assert isinstance(result, AgentRunSuccess)
    assert len(search.calls) == 1 and result.model_steps == 2 and result.tool_calls == 1


@pytest.mark.asyncio
async def test_invalid_metadata_never_silently_strips_and_executes() -> None:
    search = StubTool("search_products_filtered", output={"items": (), "has_more": False})
    provider = ScriptedModelProvider([
        call(search.definition.name, id_, {"dialogue": {
            "intent": "recommend", "updates": {"max_price_minor": "bad"},
            "evidence": {"max_price_minor": "推荐"},
        }}) for id_ in ("bad-1", "bad-2")
    ])
    result = await run(provider, search, message="推荐")
    assert isinstance(result, AgentRunFailure)
    assert not search.calls and result.model_steps == 2 and result.tool_calls == 0


@pytest.mark.asyncio
async def test_final_semantics_precede_query_feedback_and_strip_metadata() -> None:
    search = StubTool("search_products_filtered")
    provider = ScriptedModelProvider([final("explain_recommendation")])
    result = await run(provider, search, message="说说当前条件", previous_recommendation=None)
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == 1 and not search.calls
    assert "dialogue" not in result.answer


@pytest.mark.asyncio
async def test_confirmed_explanation_cannot_execute_proposed_catalog_read() -> None:
    search = StubTool("search_products_filtered")
    provider = ScriptedModelProvider([
        call(search.definition.name, "why", {"dialogue": metadata("explain_recommendation")}),
        final("explain_recommendation"),
    ])
    result = await run(provider, search, message="为什么这样选")
    assert isinstance(result, AgentRunSuccess)
    assert not search.calls and result.tool_calls == 0
    assert provider.requests[0].tools and not provider.requests[1].tools


@pytest.mark.asyncio
async def test_complete_list_third_item_uses_saved_three_after_two_item_comparison() -> None:
    detail = StubTool("get_product_detail", output=detail_output(IDS[2]))
    provider = ScriptedModelProvider([call(detail.definition.name, "third", {
        "product_id": str(IDS[0]), "dialogue": metadata("product_detail"),
    })])
    result = await run(provider, detail,
        message="回到刚才完整的三项清单，我想查看第三项的详情",
        references=SessionReferences(candidate_product_ids=IDS[:2], last_turn_intent="compare"),
        previous_recommendation=saved_recommendations(),
    )
    assert isinstance(result, AgentRunSuccess)
    assert detail.calls[0][1]["product_id"] == str(IDS[2])


@pytest.mark.asyncio
async def test_repeated_identical_comparison_displays_current_group_once() -> None:
    compare = StubTool("compare_products", output={
        "items": tuple(detail_output(id_) for id_ in IDS[:2]), "has_more": False,
        "observed_at": "2026-10-15T00:00:00Z",
    })
    provider = ScriptedModelProvider([
        call(compare.definition.name, "compare-1", {
            "product_ids": [str(id_) for id_ in IDS[:2]], "dialogue": metadata("compare"),
        }),
        call(compare.definition.name, "compare-2", {
            "product_ids": [str(id_) for id_ in IDS[:2]],
        }),
        final("compare"),
    ])
    result = await run(provider, compare, message="比较这两款",
                       references=SessionReferences(candidate_product_ids=IDS[:2]))
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    blocks = [b for b in result.presentation.blocks if isinstance(b, ProductComparisonBlock)]
    assert len(blocks) == 1 and tuple(p.product_id for p in blocks[0].data.items) == IDS[:2]
    assert any(isinstance(b, TaskOutcomeBlock) for b in result.presentation.blocks)


@pytest.mark.parametrize("variation,expected", [
    ("same_later_time", 1), ("different_order", 2), ("different_group", 2),
    ("changed_price", 2),
])
def test_comparison_dedup_preserves_distinct_public_comparisons(
    variation: str, expected: int,
) -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="比较这两款", task_mode="shopping")
    state.dialogue = DialogueDecision(state.user_message, "shopping", SessionReferences())
    for index in (0, 1):
        ids = IDS[:2]
        if index and variation == "different_order":
            ids = tuple(reversed(ids))
        elif index and variation == "different_group":
            ids = IDS[1:3]
        items = [detail_output(id_) for id_ in ids]
        if index and variation == "changed_price":
            items[0]["price_minor"] = 12000
        model_call = call("compare_products", f"compare-{index}", {})
        state.start_model_step()
        state.record_tool_call(model_call, str(index), read_only=True)
        state.record_tool_result(ToolSuccess(
            tool_call_id=model_call.request.tool_call_id, tool_name="compare_products",
            output=to_json_object({"items": items, "has_more": False,
                                   "observed_at": f"2026-10-15T00:00:0{index}Z"}),
        ))
    result = runtime(ScriptedModelProvider([]))._success(state, final("compare"))
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    blocks = [b for b in result.presentation.blocks if isinstance(b, ProductComparisonBlock)]
    assert len(blocks) == expected
    assert blocks[-1].data.observed_at.second == 1


@pytest.mark.asyncio
async def test_first_final_missing_metadata_gets_one_correction_without_query() -> None:
    search = StubTool("search_products_filtered")
    provider = ScriptedModelProvider([
        ModelAnswer(content='{"outcome":"unknown","content":"没有核验依据。"}'),
        final("recommend", dialogue=metadata("recommend", answer_scope="constraints")),
    ])
    result = await run(provider, search, message="还有什么条件没有核实？",
                       references=SessionReferences(selected_task="shopping",
                           selected_constraints={"required_features": ("抗菌认证",)}))
    assert isinstance(result, AgentRunSuccess) and result.model_steps == 2
    assert not search.calls and result.tool_calls == 0
    assert result.presentation is not None
    outcome = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert outcome.data.outcome == "unknown" and "抗菌认证" in result.answer
    assert not outcome.data.recommendations and "哪一件" not in result.answer


@pytest.mark.asyncio
async def test_constraints_scope_rejects_catalog_read_even_when_intent_is_recommend() -> None:
    search = StubTool("search_products_filtered")
    provider = ScriptedModelProvider([
        call(search.definition.name, "requirements", {
            "dialogue": metadata("recommend", answer_scope="constraints"),
        }),
        final("recommend", dialogue=metadata("recommend", answer_scope="constraints")),
    ])
    result = await run(provider, search, message="哪些条件缺少核验依据？",
                       references=SessionReferences(selected_task="shopping",
                           selected_constraints={"required_features": ("抗菌认证",)}))
    assert isinstance(result, AgentRunSuccess) and not search.calls
    # The contradictory tool plan is rejected atomically. The correction can
    # reconsider its semantic scope; the final condition review still reads nothing.
    assert provider.requests[1].tools
    assert result.model_steps == len(provider.requests) == 2 and result.tool_calls == 0
    assert result.presentation is not None
    task = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.data.answer_scope == "constraints" and not task.data.recommendations
    assert "抗菌认证" in result.answer


@pytest.mark.asyncio
async def test_negated_selection_ordinal_cannot_replace_the_read_target_or_save_selection() -> None:
    message = "不要选第二款，查看第一款详情"
    detail = StubTool("get_product_detail", output=detail_output(IDS[0]))
    provider = ScriptedModelProvider([
        call(detail.definition.name, "first", {
            "product_id": str(IDS[0]),
            "dialogue": metadata("product_detail", selection="read",
                                 evidence={"selection": message}),
        }),
        final("product_detail"),
    ])
    result = await run(provider, detail, message=message,
                       references=SessionReferences(candidate_product_ids=IDS[:3]))
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert all(item[1]["product_id"] != str(IDS[1]) for item in detail.calls)
    task = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.data.selected_product_id is None
