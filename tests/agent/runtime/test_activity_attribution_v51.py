"""A proposed activity must not become an asserted personal need in an explanation."""
# ruff: noqa: RUF001
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ModelAnswer,
    ModelToolCall,
    UserMessage,
)
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.user_context_claims import unsupported_user_context
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

FIXTURE = json.loads((Path(__file__).parent / "fixtures/v50_public_activity_attribution.json")
                     .read_text(encoding="utf-8"))
EVENTS = [e["public_event"] for e in FIXTURE["public_events"]]
NATIVE = next(e["content"] for e in EVENTS if e["kind"] == "answer")
REQUEST = ToolCallRequest.model_validate(next(e["request"] for e in EVENTS if e["kind"] == "tool"))


def previous() -> tuple[Presentation, TaskOutcome]:
    saved = Presentation.model_validate(FIXTURE["previous"])
    return saved, next(b.data for b in saved.blocks if isinstance(b, TaskOutcomeBlock))


def verifier_payload() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(NATIVE)
    # Runtime verifies/removes dialogue before handing the content to this verifier.
    payload.pop("dialogue")
    return payload


def test_real_public_overview_is_an_unsupported_activity_need() -> None:
    assert unsupported_user_context(json.loads(NATIVE)["content"], tuple(FIXTURE["user_texts"]))


def test_real_overview_is_replaced_without_losing_verified_historical_reasons() -> None:
    saved, old = previous()
    payload = verifier_payload()
    text, checked = verify_shopping_answer(json.dumps(payload, ensure_ascii=False), (),
        intent="explain_recommendation", constraints=old.constraints,
        preference_fields=old.preference_fields, previous=saved,
        user_message=FIXTURE["user_texts"][-1], user_history=tuple(FIXTURE["user_texts"][:-1]),
        structured_explanation_requested=True)
    assert payload["content"] not in text
    assert checked.data.outcome == "verified" and not checked.data.issues
    assert checked.data.summary is not None and "听音需求" not in checked.data.summary
    assert checked.data.recommendation_source_run_id == old.recommendation_source_run_id
    assert checked.data.facts == old.facts
    assert [str(r.product_id) for r in checked.data.recommendations] == [
        r["product_id"] for r in payload["recommendations"]]
    assert [r.reason for r in checked.data.recommendations] == [
        r["reason"] for r in payload["recommendations"]]
    assert [r.fact_refs for r in checked.data.recommendations] == [
        r.fact_refs for r in old.recommendations]
    assert all(r["reason"] in text for r in payload["recommendations"])
    assert [b.kind for b in Presentation(blocks=(checked,)).blocks] == ["agent_task"]


@pytest.mark.parametrize(("claim", "sources", "unsupported"), [
    ("按你的听音需求解释这些选择。", ("我主要用来办公。",), True),
    ("根据您办公时的听音偏好说明。", ("我主要用来办公。",), True),
    ("这款适合你的阅读需求。", ("我主要用来办公。",), True),
    ("按你的游戏习惯推荐。", ("我主要用来办公。",), True),
    ("按你的听音需求解释。", ("我朋友需要听音，我用来办公。",), True),
    ("按你的听音需求解释。", ("你刚才说我需要听音，我没确认。",), True),
    ("按你的听音需求解释。", ("如果我需要听音，会用耳机。",), True),
    ("按你的听音需求解释。", ("我需要听音的话再考虑耳机。",), True),
    ("按你的听音需求解释。", ("我需要听音。", "我现在不需要听音。"), True),
    ("按你的听音需求解释。", ("听音只是举例，不是我的需求。",), True),
    ("按你的听音需求解释。", ("我不需要听音。",), True),
    ("按你的听音需求解释。", ("我没说过我需要听音。",), True),
    ("你没有听音需求。", ("我没说过我需要听音。",), True),
    ("按你的听音需求解释。", ("我只是举例听音，不是真的。",), True),
    ("按你的听音需求解释。", ("我不在家听音。",), True),
    ("如果你需要听音，这款可作参考。", ("我用来办公。",), False),
    ("若你需要听音，这款可作参考。", ("我用来办公。",), False),
    ("你如果有听音需求，这款可作参考。", ("我用来办公。",), False),
    ("你有听音需求的话，可考虑耳机。", ("我用来办公。",), False),
    ("你有听音需求吗？", ("我用来办公。",), False),
    ("这不代表你有听音需求。", ("我用来办公。",), False),
    ("不能假定你有听音需求。", ("我用来办公。",), False),
    ("我不了解你的听音需求。", ("我用来办公。",), False),
    ("耳机可以用于听音，具体用途由你决定。", ("我用来办公。",), False),
    ("按你的办公需求解释。", ("我用来办公。",), False),
    ("按你的听音需求解释。", ("我需要听音。",), False),
    ("按你的听音需求解释。", ("给我推荐听音的耳机。",), False),
    ("按你的听音需求解释。", ("主要用来听音。",), False),
    ("按你的听音需求解释。", ("我需要听音。", "为什么推荐这些？"), False),
    ("你不需要听音。", ("我现在不需要听音。",), False),
])
def test_personal_need_claims_require_user_evidence_without_promoting_other_sources(
    claim: str, sources: tuple[str, ...], unsupported: bool,
) -> None:
    assert unsupported_user_context(claim, sources) is unsupported


def test_explicit_user_audio_need_keeps_the_same_natural_overview() -> None:
    saved, old = previous()
    payload = verifier_payload()
    text, checked = verify_shopping_answer(json.dumps(payload, ensure_ascii=False), (),
        intent="explain_recommendation", constraints=old.constraints,
        preference_fields=old.preference_fields, previous=saved,
        user_message=FIXTURE["user_texts"][-1],
        user_history=(*FIXTURE["user_texts"][:-1], "我也需要听音。"),
        structured_explanation_requested=True)
    assert payload["content"] in text and checked.data.outcome == "verified"


@pytest.mark.asyncio
async def test_exact_two_public_outputs_finish_with_neutral_overview_and_zero_tools() -> None:
    saved, old = previous()
    identities = tuple(item.product_id for item in old.recommendations)
    refs = SessionReferences.model_validate({
        "selected_task": "shopping", "selected_constraints": old.constraints,
        "preference_fields": old.preference_fields, "product_ids": identities,
        "candidate_product_ids": identities,
        "recommendation_source_run_id": old.recommendation_source_run_id,
        "recommendation_count_mode": old.recommendation_count_mode,
        "requested_recommendation_count": old.requested_recommendation_count,
        "last_turn_intent": "revise_recommendation",
    })
    provider = ScriptedModelProvider([ModelToolCall(request=REQUEST), ModelAnswer(content=NATIVE)])
    detail = StubTool("get_product_detail")
    agent = runtime(provider, detail)
    agent._options = replace(
        agent._options, shopping_dialogue_v2_enabled=True, max_steps=2,
        max_answer_bytes=32768, run_timeout_seconds=10, model_timeout_seconds=2,
    )
    history = tuple(message for user, assistant in zip(
        FIXTURE["user_texts"][:-1], FIXTURE["assistant_history"], strict=True,
    ) for message in (UserMessage(content=user), AssistantMessage(content=assistant)))
    result = await agent.run(run_id=RUN_ID, user_message=FIXTURE["user_texts"][-1],
        task_mode="shopping", tool_context=TOOL_CONTEXT, references=refs,
        previous_recommendation=saved, history=history)
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == len(provider.requests) == 2 and provider.remaining == 0
    assert result.tool_calls == 0 and not detail.calls
    assert json.loads(NATIVE)["content"] not in result.answer
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.outcome == "verified"
    assert task.recommendation_source_run_id == old.recommendation_source_run_id
    assert tuple(r.product_id for r in task.recommendations) == identities
    assert task.facts == old.facts
    assert all(r["reason"] in result.answer for r in json.loads(NATIVE)["recommendations"])
    assert not any(b.kind == "product_search" for b in result.presentation.blocks)
