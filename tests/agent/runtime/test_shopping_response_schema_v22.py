"""The actual V2 output schema shares envelope types and the semantic metadata contract."""

import json

# jsonschema is already pinned at runtime; its optional typing stubs are not pinned.
import jsonschema  # type: ignore[import-untyped]
import pytest

from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import ShoppingEnvelope
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    build_openai_responses_request,
)
from tests.agent.runtime.test_runtime import RUN_ID
from tests.agent.runtime.test_semantic_authority_v16 import authoritative
from tests.agent.runtime.test_semantic_evidence_source_v18 import sourced


def response(**extra: object) -> dict[str, object]:
    return {"outcome": "unknown", "content": "尚无足够的已核实资料。", "facts": [],
            "recommendations": [], "next_question": None, **extra}


def validator(decision: DialogueDecision) -> jsonschema.Draft202012Validator:
    schema = decision.response_schema()
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())


@pytest.mark.parametrize("missing", ["dialogue", "intent", "updates", "evidence"])
def test_first_response_schema_requires_the_complete_nested_semantic_decision(missing: str) -> None:
    decision = authoritative("给我推荐")
    schema = validator(decision)
    decision_metadata = sourced()
    payload = response(dialogue=decision_metadata)
    if missing == "dialogue":
        payload.pop("dialogue")
    else:
        decision_metadata.pop(missing)
    with pytest.raises(jsonschema.ValidationError):
        schema.validate(payload)
    schema.validate(response(dialogue=sourced()))


@pytest.mark.parametrize("intent", [None, "not_an_intent"])
def test_first_response_schema_rejects_null_or_invalid_semantic_intent(intent: object) -> None:
    with pytest.raises(jsonschema.ValidationError):
        validator(authoritative("推荐商品")).validate(response(
            dialogue={**sourced(), "intent": intent},
        ))


def test_confirmed_schema_keeps_sparse_metadata_and_explicit_null_removals() -> None:
    decision = authoritative("价格上限撤掉")
    decision.validate_metadata(sourced())
    schema = validator(decision)
    schema.validate(response())
    schema.validate(response(dialogue={
        "updates": {"max_price_minor": None}, "evidence": {},
        "evidence_source": "current_user_message",
    }))
    schema.validate(response(dialogue={"answer_scope": "recommendations"}))
    with pytest.raises(jsonschema.ValidationError):
        schema.validate(response(dialogue=None))
    assert not decision.response_schema()["properties"]["dialogue"]["properties"]["updates"].get(
        "required"
    )


@pytest.mark.parametrize("misplaced", [
    {"answer_scope": "recommendations"}, {"intent": "recommend"},
    {"recommended_product_id": None}, {"constraints": {"max_price_minor": 20000}},
])
def test_canonical_response_schema_rejects_misplaced_or_redundant_top_level_fields(
    misplaced: dict[str, object],
) -> None:
    decision = authoritative("推荐商品")
    with pytest.raises(jsonschema.ValidationError):
        validator(decision).validate(response(dialogue=sourced(), **misplaced))


def test_legacy_envelope_parsing_remains_compatible_while_generation_schema_is_narrower() -> None:
    legacy = response(intent="recommend", recommended_product_id=None, constraints={})
    assert ShoppingEnvelope.model_validate(legacy).intent == "recommend"
    with pytest.raises(jsonschema.ValidationError):
        validator(authoritative("推荐商品")).validate({**legacy, "dialogue": sourced()})


def test_composed_response_schema_resolves_fact_and_recommendation_definitions() -> None:
    decision = authoritative("推荐商品")
    validator(decision).validate(response(
        outcome="answer", dialogue=sourced(), recommendations=[{
            "product_id": "00000000-0000-0000-0000-000000000001", "reason": "公开介绍提供依据。",
            "fact_refs": [{"tool_call_id": "search", "path": "items.0.description"}],
        }], facts=[{"tool_call_id": "search", "path": "items.0.price_minor", "value": 20000}],
    ))


@pytest.mark.parametrize("decision_metadata", [
    sourced(max_price_minor=90000),
    {**sourced(), "intent": "explain_recommendation", "answer_scope": "constraints"},
])
def test_structurally_valid_generation_still_requires_server_semantic_checks(
    decision_metadata: dict[str, object],
) -> None:
    decision = authoritative("预算200元")
    payload = response(dialogue=decision_metadata)
    validator(decision).validate(payload)
    with pytest.raises(ValueError):
        decision.accept_answer_metadata(payload)
    assert not decision.semantic_confirmed


def test_actual_v2_context_passes_the_complete_schema_to_the_provider_format() -> None:
    state = AgentRunState(
        run_id=RUN_ID, user_message="推荐商品", task_mode="shopping", shopping_v2=True,
    )
    state.dialogue = authoritative(state.user_message)
    request = ContextBuilder().build(state, ())
    assert request.output_format == "json_schema"
    assert request.output_schema is not None
    payload = build_openai_responses_request(
        request, model="deepseek-flash", max_output_tokens=4096,
    )
    output = json.loads(json.dumps(payload["text"]))["format"]
    assert output["type"] == "json_schema" and output["name"] == "ecommerce_agent_response"
    assert output["schema"] == state.dialogue.response_schema()
    assert "strict" not in output
    assert "dialogue" in output["schema"]["required"]
    assert "intent" not in output["schema"]["properties"]
