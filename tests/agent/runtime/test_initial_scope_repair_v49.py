"""A contradictory PUBLIC scope is repaired before its read plan is committed."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelRequest, ModelToolCall
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunResult, AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolDefinition, to_json_object
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_default_count_v47 import OUTPUT, Search, _answer, _current, _task
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_runtime_answer_scope_v20 import _answer as why_answer
from tests.agent.runtime.test_runtime_answer_scope_v20 import _previous
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS

FIXTURE = json.loads((Path(__file__).parent / "fixtures/v49_public_initial_scope.json").read_text(
    encoding="utf-8"))
VISIBLE = [e["public_event"] for e in FIXTURE["public_events"]
           if e["diagnostic_kind"] == "SHOPPING_VISIBLE_MODEL"]
FIRST = ToolCallRequest.model_validate(VISIBLE[0]["request"])
NATIVE_FINAL = ModelAnswer(content=VISIBLE[1]["content"])


def _interaction_state(decision: InteractionDecision) -> tuple[object, ...]:
    return (
        decision._read_intent, decision._read_scope, tuple(decision._steps),
        decision._read_goal_evidence, dict(decision._read_call_goals),
        tuple(decision._calls), decision._requested_step_count, decision._overflow,
        decision._ambiguous,
    )


class RecordingContext(ContextBuilder):
    def __init__(self) -> None:
        super().__init__("Use only supplied tools.")
        self.snapshots: list[tuple[object, ...]] = []

    def build(self, state: AgentRunState, tools: tuple[ToolDefinition, ...]) -> ModelRequest:
        assert state.dialogue is not None and state.interaction is not None
        self.snapshots.append((
            state.dialogue._decision_state(), _interaction_state(state.interaction),
        ))
        return super().build(state, tools)


async def _run(
    responses: list[ModelAnswer | ModelToolCall], *, message: str = FIXTURE["message"],
    references: SessionReferences = EMPTY_REFERENCES, max_steps: int = 6,
) -> tuple[AgentRunResult, ScriptedModelProvider, Search, StubTool, RecordingContext]:
    provider = ScriptedModelProvider(responses)
    search = Search("search_products_filtered", output=copy.deepcopy(OUTPUT))
    cart = StubTool("get_cart", output={"items": ()})
    agent = runtime(provider, search, cart)
    context = RecordingContext()
    agent._context_builder = context
    agent._options = replace(
        agent._options, shopping_dialogue_v2_enabled=True, max_steps=max_steps,
        run_timeout_seconds=10, model_timeout_seconds=2, max_answer_bytes=32768,
    )
    agent._tool_executor = ToolExecutor(
        ToolRegistry((search, cart)), ToolExecutorOptions(2, 65536))
    result = await agent.run(
        run_id=RUN_ID, user_message=message, task_mode="shopping",
        tool_context=TOOL_CONTEXT, references=references,
    )
    return result, provider, search, cart, context


def _valid_search() -> ModelToolCall:
    return ModelToolCall(request=ToolCallRequest(
        tool_call_id="search", name="search_products_filtered", arguments=to_json_object({
            "query": "", "dialogue": {
                "intent": "recommend", "updates": {}, "evidence": {},
                "evidence_source": "current_user_message", "answer_scope": "recommendations",
            },
        }),
    ))


@pytest.mark.asyncio
async def test_actual_public_request_can_reconsider_then_publish_three_grounded_items() -> None:
    # Only the first response is recorded PUBLIC evidence; the continuation is controlled.
    result, provider, search, cart, context = await _run([
        ModelToolCall(request=FIRST), _valid_search(), _answer((0, 1, 2)),
    ])
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == len(provider.requests) == 3
    assert result.tool_calls == len(search.calls) == 1 and not cart.calls
    assert provider.remaining == 0
    repair = provider.requests[1]
    assert {t.name for t in repair.tools} == {"search_products_filtered", "get_cart"}
    current = _current(repair)
    assert current["semantic_confirmed"] is False and current["intent"] is None
    assert current["answer_scope"] == "recommendations" and current["constraints"] == {}
    assert context.snapshots[1] == context.snapshots[0]
    task = _task(result)
    assert task.intent == "recommend" and task.outcome == "verified", task.issues
    assert _current(provider.requests[-1])["answer_scope"] == "recommendations"
    assert task.answer_scope in {None, "recommendations"}
    assert task.recommendation_count_mode == "default"
    assert tuple(r.product_id for r in task.recommendations) == IDS[:3]
    assert task.selected_product_id is None
    assert all(ref.tool_call_id == "search" for r in task.recommendations for ref in r.fact_refs)


@pytest.mark.asyncio
async def test_repeated_public_contradiction_exhausts_the_existing_single_correction() -> None:
    result, provider, search, cart, context = await _run([
        ModelToolCall(request=FIRST), ModelToolCall(request=FIRST),
    ])
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "INVALID_MODEL_RESPONSE"
    assert result.model_steps == len(provider.requests) == 2
    assert result.tool_calls == 0 and not search.calls and not cart.calls
    assert provider.remaining == 0 and provider.requests[1].tools
    assert context.snapshots[1] == context.snapshots[0]


@pytest.mark.asyncio
async def test_exact_two_public_outputs_do_not_become_a_completed_recommendation() -> None:
    # Keep the real failed response intact; do not turn the native clarification into choices.
    result, provider, search, cart, _ = await _run([
        ModelToolCall(request=FIRST), NATIVE_FINAL,
    ], max_steps=2)
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "MAX_STEPS_EXCEEDED"
    assert result.model_steps == len(provider.requests) == 2
    assert result.tool_calls == 0 and not search.calls and not cart.calls
    assert provider.remaining == 0
    assert json.loads(NATIVE_FINAL.content)["recommendations"] == []


@pytest.mark.parametrize("existing_plan", [False, True])
def test_contradictory_tool_rolls_back_all_semantics_before_interaction_changes(
    existing_plan: bool,
) -> None:
    message = "整份清单给两件居家用品；我选第二款"
    decision = DialogueDecision(message, "shopping", SessionReferences(), shopping_v2=True)
    decision.activate_semantic_authority()
    interaction = InteractionDecision(
        message, "shopping", SessionReferences(), read_product_ordinals=True)
    if existing_plan:
        decision.validate_metadata({"intent": "recommend", "updates": {}, "evidence": {}})
        interaction.confirm_read_intent("recommend")
    before = (decision._decision_state(), _interaction_state(interaction))
    with (pytest.raises(ValueError, match="answer_scope=constraints"),
          decision.metadata_transaction()):
        decision.validate_metadata({
            "intent": "revise_recommendation", "answer_scope": "constraints",
            "updates": {"requested_count": 2, "use_case": "home"},
            "selection": "select", "evidence": {
                "requested_count": "整份清单给两件居家用品",
                "use_case": "居家", "selection": "我选第二款",
            },
            "evidence_source": "current_user_message",
        })
        # Ensure this is a real mutation before the expected rollback.
        assert decision.requested_count == 2 and decision.explicit_selection is True
        assert decision.constraints["use_case"] == "home"
        interaction.confirm_read_intent(
            decision.intent, answer_scope=decision.answer_scope, requested_tool="get_cart",
        )
    assert (decision._decision_state(), _interaction_state(interaction)) == before


@pytest.mark.parametrize("constraints", [{}, {"required_features": ("认证编号",)}])
@pytest.mark.asyncio
async def test_pure_final_requirement_review_remains_legal_without_reads(
    constraints: dict[str, object],
) -> None:
    references = SessionReferences.model_validate({
        "selected_task": "shopping", "selected_constraints": constraints,
    })
    final = ModelAnswer(content=json.dumps({
        "outcome": "unknown", "content": "仅回顾已记录条件。", "recommendations": [],
        "dialogue": {"intent": "recommend", "answer_scope": "constraints",
                     "updates": {}, "evidence": {}},
    }, ensure_ascii=False))
    result, provider, search, cart, _ = await _run(
        [final], message="只回顾记录中的条件，哪些缺少核验资料？", references=references)
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == len(provider.requests) == 1 and result.tool_calls == 0
    assert not search.calls and not cart.calls
    task = _task(result)
    assert task.answer_scope == "constraints" and not task.recommendations
    assert task.outcome == ("unknown" if constraints else "needs_input")


@pytest.mark.asyncio
async def test_saved_why_still_explains_three_items_without_current_reads() -> None:
    previous = _previous()
    before = previous.model_dump_json()
    provider = ScriptedModelProvider([why_answer("explain_recommendation", "recommendations")])
    search = Search("search_products_filtered", output=copy.deepcopy(OUTPUT))
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID, user_message="为什么推荐这三款？", task_mode="shopping",
        tool_context=TOOL_CONTEXT, previous_recommendation=previous,
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == 1 and result.tool_calls == 0 and not search.calls
    task = _task(result)
    assert task.intent == "explain_recommendation" and task.outcome == "verified"
    assert tuple(r.product_id for r in task.recommendations) == IDS[:3]
    assert previous.model_dump_json() == before


def test_legacy_interaction_does_not_gain_a_scope_guard() -> None:
    interaction = InteractionDecision("查看购物车", "shopping", SessionReferences())
    before = _interaction_state(interaction)
    interaction.confirm_read_intent(
        "recommend", answer_scope="constraints", requested_tool="get_cart")
    assert _interaction_state(interaction) == before

