# ruff: noqa: RUF001
"""Purpose fields and current structured read goals must not inherit keyword guesses."""

import json
from dataclasses import replace
from typing import cast

import pytest

from ecommerce_agent.agent.models.contracts import SystemMessage
from ecommerce_agent.agent.models.interaction import UiContext, UiEntity
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_comparison_answers_v23 import answer, products
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_runtime_identity_v11 import detail_output
from tests.agent.runtime.test_runtime_list_references import saved_recommendations
from tests.agent.runtime.test_runtime_semantic_v16 import call, final, metadata, run
from tests.agent.runtime.test_semantic_authority_v16 import authoritative
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS


@pytest.mark.parametrize("feature", [
    "适合桌面办公", "办公", "适合办公的商品", "通勤使用", "家用", "office use",
])
def test_pure_purpose_cannot_be_added_as_an_extra_hard_spec(feature: str) -> None:
    message = f"只给我三款{feature}的商品"
    decision = authoritative(message, SessionReferences())
    with pytest.raises(ValueError, match=r"required_features.*preferred_use_case"):
        decision.validate_metadata({
            "intent": "revise_recommendation", "evidence_source": "current_user_message",
            "updates": {"preferred_use_case": "office", "requested_count": 3,
                        "required_features": [feature]}, "evidence": {},
        })
    assert not decision.semantic_confirmed and not decision.constraints
    assert decision.requested_count is None


@pytest.mark.parametrize("feature", ["静音", "防蓝光认证编号", "办公设备认证编号", "USB4接口"])
def test_concrete_unmodelled_hard_features_are_preserved(feature: str) -> None:
    decision = authoritative(f"要求{feature}", SessionReferences())
    decision.validate_metadata(metadata("recommend", updates={"required_features": [feature]},
                                        evidence_source="current_user_message"))
    assert decision.constraints["required_features"] == [feature]


def test_inherited_feature_is_not_silently_rewritten_by_new_scope_validation() -> None:
    refs = SessionReferences(selected_constraints={"required_features": ("适合桌面办公",)})
    decision = authoritative("为什么这样选", refs)
    decision.validate_metadata(metadata("explain_recommendation"))
    assert decision.constraints["required_features"] == ["适合桌面办公"]
    decision.validate_metadata(metadata(
        "revise_recommendation", updates={"required_features": None},
        evidence_source="current_user_message",
    ))
    assert "required_features" not in decision.constraints


def read_decision(message: str) -> InteractionDecision:
    return InteractionDecision(
        message, "shopping", SessionReferences(candidate_product_ids=IDS[:3]),
        read_product_ordinals=True,
    )


def kinds(decision: InteractionDecision) -> list[str]:
    plan = decision.plan(RUN_ID)
    return [s.kind for s in plan.steps] if plan else []


def test_unconfirmed_read_plan_does_not_present_legacy_guesses_as_current_goals() -> None:
    decision = read_decision("对比你刚推荐的两款")
    assert not decision.compound and decision.plan(RUN_ID) is None


@pytest.mark.parametrize("message,intent,expected", [
    ("对比你刚推荐的两款", "compare", ["compare"]),
    ("为什么推荐这些", "explain_recommendation", []),
    ("给我三款适合办公的商品", "recommend", ["search"]),
    ("换掉第二款", "revise_recommendation", ["search"]),
    ("看看第二款的价格和规格", "product_detail", ["product_detail"]),
])
def test_confirmed_semantic_intent_replaces_historical_keyword_steps(
    message: str, intent: str, expected: list[str],
) -> None:
    decision = read_decision(message)
    decision.confirm_read_intent(intent)
    assert kinds(decision) == expected
    assert not decision.compound


def test_current_semantic_compound_preserves_two_reads_and_scopes_their_ordinals() -> None:
    message = "比较第一款和第二款，然后查看第三款详情"
    decision = read_decision(message)
    decision.confirm_read_intent("compare", goals={"goals": [
        {"kind": "compare", "evidence": "比较第一款和第二款"},
        {"kind": "product_detail", "evidence": "查看第三款详情"},
    ]})
    assert kinds(decision) == ["compare", "product_detail"] and decision.compound
    prepared = decision.prepare(ToolCallRequest(tool_call_id="pair", name="compare_products",
                            arguments=to_json_object({"product_ids": [str(IDS[1]), str(IDS[2])]})))
    assert prepared.arguments["product_ids"] == tuple(str(id_) for id_ in IDS[:2])
    detail = decision.prepare(ToolCallRequest(tool_call_id="detail", name="get_product_detail",
                            arguments={"product_id": str(IDS[0])}))
    assert detail.arguments["product_id"] == str(IDS[2])


@pytest.mark.parametrize("goals", [
    {"goals": [{"kind": "search", "evidence": "比较第一款和第二款"}]},
    {"goals": [{"kind": "compare", "evidence": "以前说过的话"}]},
    {"goals": [{"kind": "cart_change", "evidence": "比较第一款和第二款"}]},
])
def test_invalid_read_goal_is_atomic_and_cannot_authorize_another_task(goals: object) -> None:
    decision = read_decision("比较第一款和第二款")
    decision.confirm_read_intent("compare")
    with pytest.raises(ValueError):
        decision.confirm_read_intent("compare", goals=goals)
    assert kinds(decision) == ["compare"] and not decision.mutations


@pytest.mark.asyncio
async def test_runtime_historical_recommendation_mention_does_not_schedule_another_search() -> None:
    compare = StubTool("compare_products", output=cast(dict[str, ToolJsonValue], {
        "items": products(), "has_more": False,
    }))
    search = StubTool("search_products_filtered")
    provider = ScriptedModelProvider([
        call("compare_products", "compare", {"product_ids": [str(id_) for id_ in IDS[1:]],
                                          "dialogue": comparison_metadata()}),
        answer(),
    ])
    saved = saved_recent_pair()
    agent = runtime_comparison(provider, compare, search)
    result = await agent.run(
        run_id=RUN_ID, user_message="对比你刚推荐的两款", task_mode="shopping",
        tool_context=TOOL_CONTEXT, previous_recommendation=saved,
        references=SessionReferences(candidate_product_ids=IDS[1:],
                                     recommendation_source_run_id=RUN_ID),
    )
    assert isinstance(result, AgentRunSuccess)
    assert len(provider.requests) == 2 and len(compare.calls) == 1 and not search.calls
    assert not provider.requests[1].tools
    system = provider.requests[0].messages[0]
    assert isinstance(system, SystemMessage) and "<WORKFLOW_DATA>" not in system.content
    assert result.workflow is not None
    assert [s.kind for s in result.workflow.steps] == ["compare"]
    assert compare.calls[0][1]["product_ids"] == tuple(str(id_) for id_ in IDS[:2])


def saved_recent_pair() -> Presentation:
    block = saved_recommendations().blocks[0]
    assert isinstance(block, TaskOutcomeBlock)
    return Presentation(blocks=(block.model_copy(update={"data": block.data.model_copy(update={
        "recommendations": block.data.recommendations[:2],
        "recommendation_source_run_id": RUN_ID,
    })}),))


def comparison_metadata(**extra: object) -> dict[str, object]:
    return metadata("compare", decision_version=2, revision_mode=None,
                    revision_reference=None, revision_target=None, **extra)


def runtime_comparison(provider: ScriptedModelProvider, *tools: StubTool) -> AgentRuntime:
    agent = runtime(provider, *tools)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             shopping_decision_version=2)
    return agent


@pytest.mark.asyncio
async def test_recent_pair_cannot_use_current_selection_when_saved_pair_is_unavailable() -> None:
    compare = StubTool("compare_products")
    provider = ScriptedModelProvider([
        call("compare_products", "wrong", {"product_ids": [str(id_) for id_ in IDS[:2]],
                                          "dialogue": comparison_metadata()}),
        final("compare", dialogue=comparison_metadata()),
    ])
    agent = runtime_comparison(provider, compare)
    await agent.run(run_id=RUN_ID, user_message="对比你刚推荐的两款", task_mode="shopping",
                    tool_context=TOOL_CONTEXT, ui_context=UiContext(page="shop", selection=tuple(
                        UiEntity(kind="product", id=id_) for id_ in IDS[:2]
                    )))
    assert not compare.calls


@pytest.mark.asyncio
async def test_recent_pair_rejects_stale_current_quote_even_with_current_source() -> None:
    compare = StubTool("compare_products")
    provider = ScriptedModelProvider([
        call("compare_products", call_id, {"product_ids": [str(id_) for id_ in IDS[:2]],
             "dialogue": comparison_metadata(evidence={"selection": "旧商品名称"},
                                             selection="read",
                                             evidence_source="current_user_message")})
        for call_id in ("stale", "still-stale")
    ])
    result = await runtime_comparison(provider, compare).run(
        run_id=RUN_ID, user_message="对比你刚推荐的两款", task_mode="shopping",
        tool_context=TOOL_CONTEXT, previous_recommendation=saved_recent_pair(),
        references=SessionReferences(candidate_product_ids=IDS[:2],
                                     recommendation_source_run_id=RUN_ID),
    )
    assert isinstance(result, AgentRunFailure)
    assert not compare.calls


@pytest.mark.asyncio
async def test_scope_error_is_repaired_before_query_and_does_not_persist_false_hardness() -> None:
    search = StubTool("search_products_filtered", output={"items": (), "has_more": False})
    common = {"preferred_use_case": "office", "requested_count": 3}
    provider = ScriptedModelProvider([
        call(search.definition.name, "bad", {"dialogue": metadata("revise_recommendation",
             updates={**common, "required_features": ["适合桌面办公"]},
             evidence_source="current_user_message")}),
        call(search.definition.name, "fixed", {"dialogue": metadata("revise_recommendation",
             updates=common, evidence_source="current_user_message")}),
        final("revise_recommendation"),
    ])
    result = await run(provider, search, message="只给我三款适合桌面办公的商品")
    assert isinstance(result, AgentRunSuccess) and len(search.calls) == 1
    assert result.model_steps == 3 and result.tool_calls == 1
    assert result.presentation is not None
    assert "required_features" not in json.dumps(result.presentation.model_dump(mode="json"))


def test_scope_changes_rebuild_goals_without_resurrecting_a_cleared_plan() -> None:
    decision = read_decision("先说明条件，再推荐三件")
    decision.confirm_read_intent("recommend", answer_scope="constraints")
    assert kinds(decision) == []
    decision.confirm_read_intent("recommend")
    assert kinds(decision) == ["search"]
    decision.confirm_read_intent("recommend", answer_scope="constraints")
    assert kinds(decision) == []


def test_read_plan_failure_rolls_back_the_whole_dialogue_delta() -> None:
    message = "对比两款，预算五百元"
    dialogue = authoritative(message, SessionReferences())
    interaction = read_decision(message)
    with pytest.raises(ValueError), dialogue.metadata_transaction():
        dialogue.validate_metadata(metadata("compare", updates={"max_price_minor": 50000},
                                             evidence_source="current_user_message"))
        interaction.confirm_read_intent("compare", goals={"goals": [
            {"kind": "search", "evidence": message},
        ]})
    assert dialogue.constraints == {} and not dialogue.semantic_confirmed
    assert dialogue.intent is None and kinds(interaction) == []


def record_read(
    decision: InteractionDecision, request: ToolCallRequest, output: dict[str, object],
    previous: tuple[ToolSuccess, ...] = (),
) -> tuple[ToolSuccess, ...]:
    decision.record_request(request)
    result = ToolSuccess(tool_call_id=request.tool_call_id, tool_name=request.name,
                         output=to_json_object(output))
    results = (*previous, result)
    decision.activate(results)
    return results


def test_compound_progress_uses_the_call_bound_to_each_goal() -> None:
    message = "比较第一款和第二款，然后查看第三款详情"
    decision = read_decision(message)
    goals = {"goals": [
        {"kind": "compare", "evidence": "比较第一款和第二款"},
        {"kind": "product_detail", "evidence": "查看第三款详情"},
    ]}
    decision.confirm_read_intent("compare", goals=goals)
    pair = decision.prepare(ToolCallRequest(tool_call_id="pair", name="compare_products",
        arguments=to_json_object({"product_ids": [str(id_) for id_ in IDS[:2]]})))
    observations = record_read(decision, pair, {"items": products(), "has_more": False})
    decision.confirm_read_intent("compare", goals=goals)
    detail = decision.prepare(ToolCallRequest(tool_call_id="third", name="get_product_detail",
                                              arguments={"product_id": str(IDS[0])}))
    observations = record_read(decision, detail, dict(detail_output(IDS[2])), observations)
    plan = decision.plan(RUN_ID, observations=observations)
    assert plan is not None and [s.status for s in plan.steps] == ["completed", "completed"]
    assert plan.steps[0].target is None
    assert plan.steps[1].target is not None and plan.steps[1].target.id == IDS[2]


def test_repeated_kind_goals_bind_each_ordered_query_to_its_own_objects() -> None:
    message = "比较第一款和第二款，再比较第二款和第三款"
    decision = read_decision(message)
    decision.confirm_read_intent("compare", goals={"goals": [
        {"kind": "compare", "evidence": "比较第一款和第二款"},
        {"kind": "compare", "evidence": "比较第二款和第三款"},
    ]})
    first = decision.prepare(ToolCallRequest(tool_call_id="pair-1", name="compare_products",
                                             arguments={}))
    assert first.arguments["product_ids"] == tuple(str(id_) for id_ in IDS[:2])
    observations = record_read(decision, first, {"items": products(), "has_more": False})
    plan = decision.plan(RUN_ID, observations=observations)
    assert plan is not None and [s.status for s in plan.steps] == ["completed", "pending"]
    second = decision.prepare(ToolCallRequest(tool_call_id="pair-2", name="compare_products",
                                              arguments={}))
    assert second.arguments["product_ids"] == tuple(str(id_) for id_ in IDS[1:3])


@pytest.mark.asyncio
async def test_compound_primary_detail_keeps_its_scoped_successful_product() -> None:
    compare = StubTool("compare_products", output=cast(dict[str, ToolJsonValue], {
        "items": products(), "has_more": False,
    }))
    detail = StubTool("get_product_detail", output=detail_output(IDS[2]))
    message = "比较第一款和第二款，然后查看第三款详情"
    provider = ScriptedModelProvider([
        call(compare.definition.name, "compare", {
            "dialogue": metadata("product_detail"), "interaction": {"goals": [
                {"kind": "compare", "evidence": "比较第一款和第二款"},
                {"kind": "product_detail", "evidence": "查看第三款详情"},
            ]},
        }),
        call(detail.definition.name, "third", {"product_id": str(IDS[0])}),
        final("product_detail"),
    ])
    result = await run(provider, compare, detail, message=message,
                       references=SessionReferences(candidate_product_ids=IDS[:3]))
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert len(compare.calls) == len(detail.calls) == 1
    assert detail.calls[0][1]["product_id"] == str(IDS[2])
    assert "还无法核对" not in result.answer
    assert result.workflow is not None
    assert all(s.status == "completed" for s in result.workflow.steps)
