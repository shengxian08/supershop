"""Making the first decision mandatory must retain its semantic schema contract."""

import copy
from typing import Any

import jsonschema  # type: ignore[import-untyped]
import pytest

from ecommerce_agent.agent.models.dialogue import DialogueMetadata
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from tests.agent.runtime.test_semantic_authority_v16 import authoritative


def test_required_intent_keeps_annotations_and_does_not_widen_the_enum() -> None:
    schema: dict[str, Any] = DialogueMetadata.model_json_schema()
    field = schema["properties"]["intent"]
    field.update({
        "description": "Choose the currently requested action using the whole user message.",
        "examples": ["explain_recommendation"],
        "deprecated": False,
        "x-evidence-scope": "current_user_message",
    })
    original = copy.deepcopy(field)
    nonnull = next(option for option in original["anyOf"] if option.get("type") != "null")

    DialogueDecision._require_decision_schema(schema)

    required = schema["properties"]["intent"]
    annotations = {key: value for key, value in original.items() if key not in {"anyOf", "default"}}
    assert all(required.get(key) == value for key, value in annotations.items())
    assert all(required.get(key) == value for key, value in nonnull.items())
    assert "default" not in required and "anyOf" not in required
    assert original["anyOf"] == field["anyOf"]
    checker = jsonschema.Draft202012Validator({"$defs": schema.get("$defs", {}), **required})
    enum = schema["$defs"]["TurnIntent"]["enum"] if "$ref" in nonnull else nonnull["enum"]
    for intent in enum:
        checker.validate(intent)
    invalid_values: tuple[object, ...] = (None, "invented_action", 1, {}, [])
    for invalid in invalid_values:
        with pytest.raises(jsonschema.ValidationError):
            checker.validate(invalid)


@pytest.mark.parametrize("response_schema", [False, True])
def test_actual_first_decision_retains_the_domain_intent_contract(response_schema: bool) -> None:
    source = DialogueMetadata.model_json_schema()["properties"]["intent"]
    decision = authoritative("Explain the choices in the earlier list.")
    schema = decision.response_schema() if response_schema else decision.metadata_schema(
        require_decision=True,
    )
    metadata = schema["properties"]["dialogue"] if response_schema else schema
    generated = metadata["properties"]["intent"]
    annotations = {key: value for key, value in source.items() if key not in {"anyOf", "default"}}
    assert annotations
    assert all(generated.get(key) == value for key, value in annotations.items())
    assert "intent" in metadata["required"]
    nonnull = next(option for option in source["anyOf"] if option.get("type") != "null")
    assert all(generated.get(key) == value for key, value in nonnull.items())
    assert "anyOf" not in generated


def test_later_metadata_remains_optional_and_domain_schema_is_unchanged() -> None:
    before = DialogueMetadata.model_json_schema()
    decision = authoritative("Explain the choices in the earlier list.")
    decision.metadata_schema(require_decision=True)
    decision.validate_metadata({"intent": "explain_recommendation", "updates": {}, "evidence": {}})
    schema = decision.response_schema()
    assert "dialogue" not in schema["required"]
    assert "anyOf" in schema["properties"]["dialogue"]["properties"]["intent"]
    assert DialogueMetadata.model_json_schema() == before
