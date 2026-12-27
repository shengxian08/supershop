"""Captured frames with derived state/tool evidence; local regression, not provider replay."""

# ruff: noqa: RUF001
import copy
import json
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome, verify_shopping_answer
from ecommerce_agent.agent.runtime.state import AgentRunState, complete_recommendation
from ecommerce_agent.agent.runtime.user_context_claims import unsupported_user_context
from ecommerce_agent.agent.runtime.verified_retention import verified_prior_retention
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcome
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolDefinition, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor
from tests.agent.runtime.test_runtime import TOOL_CONTEXT

F = json.loads(
    (Path(__file__).parent / "fixtures/v59_verified_retention.json").read_text(encoding="utf-8")
)
PRIOR = Presentation.model_validate(F["prior"])


def task_of(presentation: Presentation | None) -> TaskOutcome:
    task = previous_outcome(presentation)
    assert task is not None
    return task


OLD = task_of(PRIOR)
CURRENT = UUID(F["run_id"])


def references() -> SessionReferences:
    # Same explicitly DERIVED SessionReferences projection used by diagnosis.
    return SessionReferences.model_validate(
        {
            "selected_task": "shopping",
            "selected_constraints": OLD.constraints,
            "recommendation_count_mode": OLD.recommendation_count_mode,
            "requested_recommendation_count": OLD.requested_recommendation_count,
            "recommendation_source_run_id": OLD.recommendation_source_run_id,
            "displayed_recommendation_source_run_id": OLD.recommendation_source_run_id,
            "candidate_product_ids": tuple(r.product_id for r in OLD.recommendations),
            "product_ids": tuple(r.product_id for r in OLD.recommendations),
            "recommended_product_id": OLD.recommended_product_id,
            "last_turn_intent": OLD.intent,
            "pending_question": OLD.next_question,
        }
    )


class OfflineExecutor:
    def __init__(self, output: Any) -> None:
        self.output = output
        self.calls: list[Any] = []

    def definitions(self, *args: Any) -> tuple[ToolDefinition, ...]:
        return tuple(
            ToolDefinition(
                name=name,
                description="Offline read-only shape stub.",
                input_schema={"type": "object", "properties": {}},
                read_only=True,
            )
            for name in (
                "search_products_filtered",
                "get_product_detail",
                "compare_products",
                "get_order",
                "get_order_status",
            )
        )

    async def task_access_allowed(self, context: Any) -> bool:
        return True

    async def execute(self, request: Any, context: Any, *, model_step: int) -> ToolSuccess:
        self.calls.append(request)
        return ToolSuccess(
            tool_call_id=request.tool_call_id, tool_name=request.name, output=self.output
        )


async def revise(
    final: str | None = None,
    *,
    prior: Presentation | None = PRIOR,
    refs: SessionReferences | None = None,
    output: Any = None,
    corrected: dict[str, Any] | None = None,
) -> tuple[Any, Any, Any]:
    provider = ScriptedModelProvider(
        [
            ModelToolCall(request=ToolCallRequest.model_validate(F["original"])),
            ModelToolCall(request=ToolCallRequest.model_validate(corrected or F["corrected"])),
            ModelAnswer(content=F["tail"] if final is None else final),
        ]
    )
    executor = OfflineExecutor(F["observations"][1] if output is None else output)
    agent = AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder("Use only supplied tools."),
        tool_executor=cast(ToolExecutor, executor),
        options=AgentRuntimeOptions(
            6, 5, 10, 2, 20000, shopping_dialogue_v2_enabled=True, shopping_decision_version=2
        ),
    )
    result = await agent.run(
        run_id=CURRENT,
        user_message=F["t2_message"],
        task_mode="shopping",
        reasoning_effort="high",
        references=refs or references(),
        previous_recommendation=prior,
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess), result
    return result, provider, executor


@pytest.mark.asyncio
async def test_captured_bad_tail_retains_unique_verified_subset_with_fresh_source() -> None:
    result, provider, executor = await revise()
    assert isinstance(result, AgentRunSuccess), result
    task = task_of(result.presentation)
    assert task is not None and task.outcome == "verified"
    assert task.answer_origin == "fallback" and task.intent == "revise_recommendation"
    assert task.recommendation_source_run_id == CURRENT
    assert [r.product_id for r in task.recommendations] == [
        r.product_id for r in OLD.recommendations[:2]
    ]
    assert [r.reason for r in task.recommendations] == [r.reason for r in OLD.recommendations[:2]]
    assert task.constraints["max_price_minor"] == 10000
    assert (
        task.recommendation_count_mode == "specified" and task.requested_recommendation_count == 2
    )
    assert "保留" in result.answer and "上次" in result.answer
    assert "150" not in result.answer and "DSML" not in result.answer
    assert {r.tool_call_id for rec in task.recommendations for r in rec.fact_refs} == {
        F["corrected"]["tool_call_id"]
    }
    assert {fact.tool_call_id for fact in task.facts} == {F["corrected"]["tool_call_id"]}
    assert result.presentation is not None
    assert [
        p.product_id
        for b in result.presentation.blocks
        if isinstance(b, ProductSearchBlock)
        for p in b.data.items
    ] == [r.product_id for r in task.recommendations]
    projected = project_references(references(), result.presentation)
    assert projected.recommendation_source_run_id == CURRENT
    assert projected.displayed_recommendation_source_run_id is None
    assert projected.candidate_product_ids == tuple(r.product_id for r in task.recommendations)
    assert projected.requested_recommendation_count == 2
    assert projected.selected_constraints is not None
    assert projected.selected_constraints["max_price_minor"] == 10000
    assert len(provider.requests) == result.model_steps == 3
    assert len(executor.calls) == result.tool_calls == 1
    assert [r.output_format for r in provider.requests] == [
        "json_schema",
        "json_object",
        "json_object",
    ]
    assert [len(r.tools) for r in provider.requests] == [5, 5, 0]
    assert all(r.reasoning_effort == "high" for r in provider.requests)
    assert (
        "evidence.revision_mode requires a current quote or explicit current_user_message source"
        in provider.requests[1].messages[0].content
    )
    assert "<REJECTED_SHOPPING_DATA>" not in provider.requests[2].messages[0].content


def test_exact_original_metadata_rejection_rolls_back_atomically() -> None:
    decision = DialogueDecision(
        F["t2_message"], "shopping", references(), shopping_v2=True, decision_version=2
    )
    decision.activate_semantic_authority()
    before = decision._decision_state()
    with (
        pytest.raises(ValueError, match=r"evidence\.revision_mode requires a current quote"),
        decision.metadata_transaction(),
    ):
        decision.validate_metadata(F["original"]["arguments"]["dialogue"])
    assert decision._decision_state() == before
    assert decision.constraints["max_price_minor"] == 15000
    assert not decision.semantic_confirmed


@pytest.mark.asyncio
async def test_valid_model_answer_keeps_its_checked_order_and_words() -> None:
    final = copy.deepcopy(F["valid_final"])
    final["recommendations"].reverse()
    final["content"] = "本轮先看雨伞，再看保温杯。"
    result, _, _ = await revise(json.dumps(final, ensure_ascii=False))
    task = task_of(result.presentation)
    assert task.outcome == "verified" and task.answer_origin == "grounded"
    assert [str(r.product_id) for r in task.recommendations] == [
        r["product_id"] for r in final["recommendations"]
    ]
    assert task.summary == final["content"]


def test_exact_actual_intro_is_natural_and_unmodified() -> None:
    observation = ToolSuccess(
        tool_call_id=F["t1_request"]["tool_call_id"],
        tool_name="search_products_filtered",
        output=F["observations"][0],
    )
    text, block = verify_shopping_answer(
        F["t1_final"],
        (observation,),
        intent="recommend",
        constraints=OLD.constraints,
        user_message=F["t1_message"],
        requested_count=3,
        count_mode="specified",
        run_id=OLD.recommendation_source_run_id,
    )
    original = json.loads(F["t1_final"])["content"]
    assert block.data.summary == original and text.startswith(original)
    assert block.data.outcome == "verified" and not block.data.issues


@pytest.mark.parametrize(
    "text",
    [
        "你平时经常使用保温杯。",
        "还不清楚你平时的使用习惯，但你每天通勤。",
        "还不清楚你平时的使用习惯，你经常出差。",
        "朋友还不清楚，你平时经常在办公室工作。",
        "还不清楚朋友的习惯，你每天在宿舍学习。",
        "朋友还不清楚你平时经常在办公室工作。",
    ],
)
def test_denied_knowledge_does_not_excuse_another_positive_claim(text: str) -> None:
    assert unsupported_user_context(text, (F["t1_message"],))


@pytest.mark.asyncio
async def test_irrecoverable_structure_explains_task_incompletion_honestly() -> None:
    result, _, _ = await revise(prior=None)
    task = task_of(result.presentation)
    assert task.outcome == "unknown" and task.facts and not task.recommendations
    assert "未能完成" in result.answer
    assert "缺少的商品规格" not in result.answer
    assert "JSON" not in result.answer and "DSML" not in result.answer


def test_real_unknown_feature_retains_missing_evidence_guidance() -> None:
    _, task = verify_shopping_answer(
        json.dumps(
            {
                "outcome": "answer",
                "content": "建议这款",
                "recommendations": F["valid_final"]["recommendations"],
            },
            ensure_ascii=False,
        ),
        (
            ToolSuccess(
                tool_call_id=F["corrected"]["tool_call_id"],
                tool_name="search_products_filtered",
                output=F["observations"][1],
            ),
        ),
        intent="recommend",
        constraints={"category": "daily", "required_features": ["明确的食品接触认证"]},
        user_message="必须有明确的食品接触认证",
        requested_count=2,
        count_mode="specified",
    )
    assert task.data.outcome == "unknown"
    assert task.data.summary is not None
    assert "规格" in task.data.summary or "依据" in task.data.summary


def retention_state() -> tuple[AgentRunState, tuple[ToolCallRequest, ToolSuccess]]:
    state = AgentRunState(
        run_id=CURRENT,
        user_message=F["t2_message"],
        references=references(),
        previous_recommendation=PRIOR,
        task_mode="shopping",
        shopping_v2=True,
    )
    state.dialogue = DialogueDecision(
        F["t2_message"], "shopping", references(), shopping_v2=True, decision_version=2
    )
    state.dialogue.activate_semantic_authority()
    raw = ToolCallRequest.model_validate(F["corrected"])
    prepared = state.dialogue.prepare(raw)
    result = ToolSuccess(
        tool_call_id=prepared.tool_call_id,
        tool_name=prepared.name,
        output=copy.deepcopy(F["observations"][1]),
    )
    state.record_tool_call(ModelToolCall(request=raw), "offline-proof", read_only=True)
    state.record_tool_result(result)
    return state, (prepared, result)


@pytest.mark.parametrize(
    "reason",
    [
        "每件150元内，符合你的要求。",
        "每款140元之内，符合你的要求。",
        "价格低于130元。",
        "价格不到120元。",
        "价格不高于110元。",
        "售价99元。",
    ],
)
def test_approved_complete_old_monetary_reason_cannot_be_reused(reason: str) -> None:
    # Verify the old claim, then preserve the complete prior facts/cards/refs.
    # Rebuilding a presentation from this verifier's reduced fact set would test
    # incomplete-prior rejection instead of the reported stale-bound defect.
    envelope = json.loads(F["t1_final"])
    envelope["recommendations"][0]["reason"] = reason
    _, approved = verify_shopping_answer(
        json.dumps(envelope, ensure_ascii=False),
        (
            ToolSuccess(
                tool_call_id=F["t1_request"]["tool_call_id"],
                tool_name="search_products_filtered",
                output=F["observations"][0],
            ),
        ),
        intent="recommend",
        constraints=OLD.constraints,
        user_message=F["t1_message"],
        requested_count=3,
        count_mode="specified",
        run_id=OLD.recommendation_source_run_id,
    )
    assert approved.data.outcome == "verified" and not approved.data.issues
    assert approved.data.recommendations[0].reason == reason
    changed = OLD.model_copy(
        update={
            "recommendations": (
                OLD.recommendations[0].model_copy(update={"reason": reason}),
                *OLD.recommendations[1:],
            ),
            "recommendation_reasons": (reason, *OLD.recommendation_reasons[1:]),
        }
    )
    prior = PRIOR.model_copy(
        update={
            "blocks": tuple(
                block.model_copy(update={"data": changed}) if block.kind == "agent_task" else block
                for block in PRIOR.blocks
            )
        }
    )
    assert complete_recommendation(prior)
    assert changed.facts == OLD.facts
    assert tuple(r.fact_refs for r in changed.recommendations) == tuple(
        r.fact_refs for r in OLD.recommendations
    )
    state, pair = retention_state()
    state.previous_recommendation = prior
    assert verified_prior_retention(state, F["tail"], pair) is None


@pytest.mark.asyncio
async def test_valid_model_monetary_reason_keeps_ordinary_verifier_precedence() -> None:
    final = copy.deepcopy(F["valid_final"])
    final["recommendations"][0]["reason"] = "售价99元。"
    result, provider, executor = await revise(json.dumps(final, ensure_ascii=False))
    task = task_of(result.presentation)
    assert task.outcome == "verified" and task.answer_origin == "grounded"
    assert task.recommendations[0].reason == "售价99元。"
    assert task.recommendation_source_run_id == CURRENT
    assert len(provider.requests) == 3 and len(executor.calls) == 1


def test_recovery_preserves_prior_order_when_current_search_order_is_reversed() -> None:
    state, (request, result) = retention_state()
    output = copy.deepcopy(F["observations"][1])
    output["items"].reverse()
    result = result.model_copy(update={"output": output})
    state._transcript[-1] = result
    recovered = verified_prior_retention(state, F["tail"], (request, result))
    assert recovered is not None
    _, block = recovered
    assert [r.product_id for r in block.data.recommendations] == [
        r.product_id for r in OLD.recommendations[:2]
    ]
    assert [r.fact_refs[0].path for r in block.data.recommendations] == [
        "items.1.description",
        "items.0.description",
    ]


def test_missing_semantic_authority_and_target_are_not_recovered() -> None:
    from ecommerce_agent.agent.models.dialogue import RevisionTarget

    state, pair = retention_state()
    assert state.dialogue is not None
    state.dialogue.semantic_authority = False
    assert verified_prior_retention(state, F["tail"], pair) is None
    state.dialogue.semantic_authority = True
    state.dialogue.revision_target = RevisionTarget(position=1, quote="第一款")
    assert verified_prior_retention(state, F["tail"], pair) is None


@pytest.mark.parametrize(
    "guard",
    [
        "extra_candidate",
        "new_candidate",
        "has_more",
        "truncated",
        "continuation",
        "query_narrowing",
        "absent_source",
        "foreign_source",
        "incomplete_source",
        "budget_same",
        "budget_increased",
        "count_same",
        "count_increased",
        "count_unspecified",
        "category_changed",
        "currency_changed",
        "purpose_changed",
        "exclusions_changed",
        "preference_changed",
        "targeted_replace",
        "replace_all",
        "unconfirmed",
        "changed_cited_fact",
        "missing_cited_fact",
        "stale_budget_claim",
        "no_search_proof",
        "same_turn_scope_change",
        "prior_policy_mismatch",
        "incomplete_prior_facts",
    ],
)
def test_retention_fails_closed_when_any_required_proof_is_missing(guard: str) -> None:
    state, pair = retention_state()
    decision = state.dialogue
    assert decision is not None
    request, result = pair
    output = copy.deepcopy(F["observations"][1])
    if guard in {"extra_candidate", "new_candidate"}:
        row = copy.deepcopy(output["items"][0])
        row["product_id"] = str(UUID(int=999))
        if guard == "extra_candidate":
            output["items"].append(row)
        else:
            output["items"][0] = row
    elif guard in {"has_more", "truncated"}:
        output[guard] = True
    elif guard == "continuation":
        output["next_offset"] = 2
    elif guard == "query_narrowing":
        request = request.model_copy(update={"arguments": {**request.arguments, "query": "保温杯"}})
    elif guard == "absent_source":
        state.previous_recommendation = None
    elif guard == "foreign_source":
        state.references = state.references.model_copy(
            update={
                "recommendation_source_run_id": UUID(int=999),
                "displayed_recommendation_source_run_id": UUID(int=999),
            }
        )
    elif guard == "incomplete_source":
        state.previous_recommendation = PRIOR.model_copy(update={"truncated": True})
    elif guard in {"budget_same", "budget_increased", "same_turn_scope_change"}:
        decision.constraints["max_price_minor"] = {
            "budget_same": 15000,
            "budget_increased": 20000,
            "same_turn_scope_change": 9000,
        }[guard]
    elif guard in {"count_same", "count_increased"}:
        decision.requested_count = 3 if guard == "count_same" else 4
    elif guard == "count_unspecified":
        decision.count_mode, decision.requested_count = "default", None
    elif guard.endswith("_changed"):
        key, value = {
            "category_changed": ("category", "home"),
            "currency_changed": ("currency", "USD"),
            "purpose_changed": ("use_case", "office"),
            "exclusions_changed": ("exclude_terms", ["杯"]),
        }.get(guard, ("category", "daily"))
        if guard == "preference_changed":
            decision.preference_fields.add("use_case")
        else:
            decision.constraints[key] = value
    elif guard == "targeted_replace":
        decision.revision_mode = "replace_one"
    elif guard == "replace_all":
        decision.revision_mode = "replace_all"
    elif guard == "unconfirmed":
        decision.semantic_confirmed = False
    elif guard == "changed_cited_fact":
        output["items"][0]["description"] = "更改后的另一份商品介绍"
    elif guard == "missing_cited_fact":
        output["items"][0].pop("description")
    elif guard in {"stale_budget_claim", "incomplete_prior_facts"}:
        old = OLD.model_copy(
            update=(
                {
                    "recommendations": (
                        OLD.recommendations[0].model_copy(
                            update={"reason": "每件150元以内，符合你的预算。"}
                        ),
                        *OLD.recommendations[1:],
                    )
                }
                if guard == "stale_budget_claim"
                else {"facts": OLD.facts[1:]}
            )
        )
        state.previous_recommendation = PRIOR.model_copy(
            update={
                "blocks": tuple(
                    block.model_copy(update={"data": old}) if block.kind == "agent_task" else block
                    for block in PRIOR.blocks
                )
            }
        )
    elif guard == "prior_policy_mismatch":
        state.references = state.references.model_copy(
            update={"selected_constraints": {**OLD.constraints, "max_price_minor": 20000}}
        )
    elif guard != "no_search_proof":
        raise AssertionError(guard)
    if output != F["observations"][1]:
        result = result.model_copy(update={"output": output})
        state._transcript[-1] = result
    assert (
        verified_prior_retention(
            state, F["tail"], None if guard == "no_search_proof" else (request, result)
        )
        is None
    )


@pytest.mark.asyncio
async def test_why_after_recovery_keeps_current_source_facts_and_no_cards_or_search() -> None:
    recovered, _, _ = await revise()
    prior = recovered.presentation
    checked = task_of(prior)
    refs = project_references(references(), prior)
    answer = {
        "outcome": "answer",
        "content": "下面说明刚才这两款商品的选择依据。",
        "dialogue": {
            "decision_version": 2,
            "intent": "explain_recommendation",
            "updates": {},
            "revision_mode": None,
            "revision_reference": None,
            "revision_target": None,
            "evidence_source": "current_user_message",
            "evidence": {},
        },
        "recommendations": [rec.model_dump(mode="json") for rec in checked.recommendations],
    }
    provider = ScriptedModelProvider([ModelAnswer(content=json.dumps(answer, ensure_ascii=False))])
    executor = OfflineExecutor({})
    agent = AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder("Use only supplied tools."),
        tool_executor=cast(ToolExecutor, executor),
        options=AgentRuntimeOptions(
            6, 5, 10, 2, 20000, shopping_dialogue_v2_enabled=True, shopping_decision_version=2
        ),
    )
    result = await agent.run(
        run_id=UUID(int=1001),
        user_message="为什么推荐这两款？",
        task_mode="shopping",
        reasoning_effort="high",
        references=refs,
        previous_recommendation=prior,
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess), result
    task = task_of(result.presentation)
    assert task.outcome == "verified"
    assert task.recommendations == checked.recommendations and task.facts == checked.facts
    assert task.recommendation_source_run_id == CURRENT
    assert task.constraints["max_price_minor"] == 10000 and task.requested_recommendation_count == 2
    assert result.tool_calls == 0 and not executor.calls and len(provider.requests) == 1
    assert result.presentation is not None
    assert not any(isinstance(b, ProductSearchBlock) for b in result.presentation.blocks)
    projected = project_references(refs, result.presentation)
    assert projected.recommendation_source_run_id == CURRENT
    assert projected.candidate_product_ids == refs.candidate_product_ids
    assert projected.selected_constraints is not None
    assert projected.selected_constraints["max_price_minor"] == 10000
    assert projected.requested_recommendation_count == 2
    assert "150" not in result.answer
