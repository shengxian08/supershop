# ruff: noqa: RUF001
"""Invalid discovery capacity is corrected before V2 tool execution."""

import json
from dataclasses import replace

import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, SystemMessage
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.agent.runtime.runtime import _semantic_error_detail
from ecommerce_agent.commerce.shopping import ProductFilter
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, to_json_object
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

TOO_MANY = tuple(f"private_discovery_{index}" for index in range(6))
CORRECTED = (TOO_MANY[5], TOO_MANY[4], TOO_MANY[2], TOO_MANY[1])
REFERENCES = SessionReferences(
    selected_task="shopping", selected_constraints={
        "use_case": "office", "exclude_terms": ("耳机", "音箱"),
    }, preference_fields=("use_case",),
)


def _call(id_: str, terms: tuple[str, ...], *, metadata: bool = True) -> ModelToolCall:
    arguments: dict[str, object] = {"query_terms": list(terms)}
    if metadata:
        arguments["dialogue"] = {
            "intent": "revise_recommendation", "updates": {}, "evidence": {},
        }
    return ModelToolCall(request=ToolCallRequest(
        tool_call_id=id_, name="search_products_filtered", arguments=to_json_object(arguments),
    ))


def _unknown() -> ModelAnswer:
    return ModelAnswer(content=json.dumps({
        "outcome": "unknown", "content": "本次未获得符合条件的候选。", "recommendations": [],
    }, ensure_ascii=False))


def test_capacity_feedback_contains_safe_bounds_but_not_rejected_terms() -> None:
    with pytest.raises(ValidationError) as raised:
        ProductFilter(query_terms=TOO_MANY)
    detail = _semantic_error_detail(raised.value)
    assert "query_terms: too_long" in detail
    assert "max_length=4" in detail and "actual_length=6" in detail
    assert all(term not in detail for term in TOO_MANY)
    assert "field_type" not in detail and len(detail) <= 500


def test_validation_feedback_excludes_non_numeric_context_and_nonfinite_values() -> None:
    secret = "rejected-provider-text-must-not-appear"
    error = ValidationError.from_exception_data("Discovery", [{
        "type": "too_long", "loc": ("query_terms",), "input": [secret] * 6,
        "ctx": {"field_type": secret, "max_length": 4, "actual_length": 6,
                "ge": {"private": secret}, "gt": secret, "lt": True, "le": float("inf")},
    }])
    detail = _semantic_error_detail(error)
    assert detail == "query_terms: too_long (max_length=4, actual_length=6)"
    assert secret not in detail


def test_numeric_scalar_limit_is_reported_without_the_bad_scalar() -> None:
    with pytest.raises(ValidationError) as raised:
        ProductFilter(limit=21)
    assert _semantic_error_detail(raised.value) == "limit: less_than_equal (le=20)"


@pytest.mark.asyncio
async def test_v2_six_to_four_terms_corrects_once_before_execution_and_keeps_semantics() -> None:
    provider = ScriptedModelProvider([
        _call("invalid", TOO_MANY), _call("corrected", CORRECTED, metadata=False), _unknown(),
    ])
    search = StubTool("search_products_filtered", output={"items": (), "has_more": False})
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message="第二件换一个，其他条件保持",
                             task_mode="shopping", tool_context=TOOL_CONTEXT,
                             references=REFERENCES)
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert result.model_steps == 3 and result.tool_calls == len(search.calls) == 1
    feedback = provider.requests[1].messages[0]
    assert isinstance(feedback, SystemMessage)
    assert "query_terms: too_long" in feedback.content
    assert "max_length=4" in feedback.content and "actual_length=6" in feedback.content
    assert all(term not in feedback.content for term in TOO_MANY)
    assert provider.requests[1].tools
    arguments = search.calls[0][1]
    assert arguments["query_terms"] == CORRECTED
    assert arguments["exclude_terms"] == ("耳机", "音箱")
    assert arguments["preferred_use_case"] == "office" and not arguments.get("use_case")
    task = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.data.constraints == {"use_case": "office", "exclude_terms": ["耳机", "音箱"]}
    assert task.data.preference_fields == ("use_case",)
    assert "query_terms" not in task.data.constraints


@pytest.mark.asyncio
@pytest.mark.parametrize("budget_spent", [False, True])
async def test_repeated_capacity_error_or_spent_correction_budget_never_executes(
    budget_spent: bool,
) -> None:
    provider = ScriptedModelProvider([
        _call("first", TOO_MANY, metadata=not budget_spent), _call("second", TOO_MANY),
    ])
    search = StubTool("search_products_filtered")
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message="继续推荐，其他条件保持",
                             task_mode="shopping", tool_context=TOOL_CONTEXT,
                             references=REFERENCES)
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert result.model_steps == len(provider.requests) == 2
    assert result.tool_calls == 0 and not search.calls
    assert "查询没有成功" in result.answer
    task = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.data.outcome == "unknown" and not task.data.recommendations
    assert task.data.constraints == {"use_case": "office", "exclude_terms": ["耳机", "音箱"]}
    assert task.data.preference_fields == ("use_case",)


@pytest.mark.asyncio
async def test_twice_invalid_semantic_metadata_still_fails_without_confirmed_state() -> None:
    provider = ScriptedModelProvider([
        _call("first", TOO_MANY, metadata=False), _call("second", TOO_MANY, metadata=False),
    ])
    search = StubTool("search_products_filtered")
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message="继续推荐", task_mode="shopping",
                             tool_context=TOOL_CONTEXT, references=REFERENCES)
    assert isinstance(result, AgentRunFailure) and result.error.code == "INVALID_MODEL_RESPONSE"
    assert result.model_steps == 2 and result.tool_calls == 0 and not search.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,message", [
    (False, "继续推荐，其他条件保持"), (True, "把第一款加入购物车"),
])
async def test_legacy_and_write_turns_keep_existing_prepare_failure_path(
    enabled: bool, message: str,
) -> None:
    provider = ScriptedModelProvider([_call("first", TOO_MANY), _call("second", TOO_MANY)])
    search = StubTool("search_products_filtered")
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=enabled)
    result = await agent.run(run_id=RUN_ID, user_message=message, task_mode="shopping",
                             tool_context=TOOL_CONTEXT, references=REFERENCES)
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == 2 and result.tool_calls == 2 and not search.calls
    feedback = provider.requests[1].messages[0]
    assert isinstance(feedback, SystemMessage) and "query_terms: too_long" not in feedback.content
