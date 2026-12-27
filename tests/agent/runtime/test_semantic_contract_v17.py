# ruff: noqa: RUF001
"""The semantic contract exposes supported deltas and permits grounded corrections."""

import json

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.state import AgentRunState
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_replay_constraints import office, search
from tests.agent.runtime.test_runtime import RUN_ID
from tests.agent.runtime.test_semantic_authority_v16 import authoritative, metadata


@pytest.mark.parametrize("message,count", [
    ("想给每天写文档、做表格的工位添两样东西，帮我挑挑", 2),
    ("推荐三款办公室可以用的东西", 3),
    ("清单补成四样", 4),
    ("总数锁定十二件", 12),
])
def test_quoted_semantic_count_is_a_turn_decision_not_a_catalog_filter(
    message: str, count: int,
) -> None:
    decision = authoritative(message)
    prepared = decision.prepare(search(dialogue=metadata(message, requested_count=count)))
    assert decision.requested_count == count
    assert "requested_count" not in decision.constraints
    assert "requested_count" not in prepared.arguments


@pytest.mark.parametrize("message,count", [
    ("只要两款", 3), ("两百元以内", 2), ("给两个理由", 2),
    ("看第二款", 2), ("给0件", 0), ("给21件", 21),
    ("给两件", True), ("给两件", "2"), ("给两件", 2.0),
])
def test_semantic_count_rejects_wrong_number_unit_or_type(message: str, count: object) -> None:
    decision = authoritative(message)
    with pytest.raises(ValueError):
        decision.validate_metadata(metadata(message, requested_count=count))
    assert decision.requested_count is None
    assert not decision.semantic_confirmed


@pytest.mark.parametrize("message", [
    "第二款换掉，另选一件", "清单第二款换掉，另选一件",
    "把推荐列表的第二款换掉，另选一件", "整份清单第二款换掉，另选一件",
])
def test_local_replacement_quantity_cannot_resize_the_whole_recommendation_list(
    message: str,
) -> None:
    decision = authoritative(message)
    with pytest.raises(ValueError):
        decision.validate_metadata(metadata(message, requested_count=1))
    assert decision.requested_count is None


@pytest.mark.parametrize("scope", ["整份清单扩为四样", "清单扩为四样"])
def test_explicit_whole_list_count_can_accompany_local_replacement(scope: str) -> None:
    message = "第二款换掉，" + scope
    decision = authoritative(message)
    decision.validate_metadata({
        **metadata(message, requested_count=4),
        "evidence": {"requested_count": scope},
    })
    assert decision.requested_count == 4


def test_same_turn_hard_purpose_can_be_corrected_using_the_same_user_quote() -> None:
    message = "只给我三款适合桌面办公的商品"
    decision = authoritative(message)
    decision.prepare(search(dialogue=metadata(message, use_case="office")))
    assert not decision.preference_fields
    prepared = decision.prepare(search(dialogue=metadata(message, preferred_use_case="office")))
    assert decision.preference_fields == {"use_case"}
    assert "use_case" not in prepared.arguments
    assert prepared.arguments["preferred_use_case"] == "office"


def test_verified_hard_purpose_remains_hard_when_same_value_preference_is_added() -> None:
    refs = office().model_copy(update={"preference_fields": ()})
    decision = authoritative("也考虑办公用途偏好", refs)
    decision.validate_metadata(metadata(decision.message, preferred_use_case="office"))
    assert not decision.preference_fields
    assert decision.constraints["use_case"] == "office"


def test_explicitly_released_verified_hard_purpose_does_not_protect_a_later_draft() -> None:
    decision = authoritative("旧的用途要求撤掉，在家使用就好", office().model_copy(update={
        "preference_fields": (),
    }))
    decision.validate_metadata(metadata(decision.message, use_case=None))
    decision.validate_metadata(metadata(decision.message, use_case="home"))
    decision.validate_metadata(metadata(decision.message, preferred_use_case="home"))
    assert decision.preference_fields == {"use_case"}


def test_failed_delta_rolls_back_count_and_verified_hard_protection() -> None:
    message = "旧用途撤掉，给两件"
    decision = authoritative(message, office().model_copy(update={"preference_fields": ()}))
    with pytest.raises(ValueError):
        decision.validate_metadata(metadata(
            message, use_case=None, requested_count=2, noise_cancelling=1,
        ))
    assert decision.requested_count is None
    decision.validate_metadata(metadata(message, preferred_use_case="office"))
    assert not decision.preference_fields
    assert decision.constraints["use_case"] == "office"


def test_semantic_updates_schema_names_and_types_the_actual_supported_fields() -> None:
    state = AgentRunState(
        run_id=RUN_ID, user_message="给两件办公用品", task_mode="shopping", shopping_v2=True,
    )
    state.dialogue = authoritative(state.user_message, SessionReferences())
    tool = StubTool("search_products_filtered").definition
    request = ContextBuilder().build(state, (tool,))
    schema = json.loads(request.tools[0].model_dump_json())["input_schema"]
    updates = schema["properties"]["dialogue"]["properties"]["updates"]
    assert updates["additionalProperties"] is False
    assert "requested_count" in updates["properties"]
    assert updates["properties"]["requested_count"]["maximum"] == 20
    assert "exclude_terms" in updates["properties"]
    assert "excluded_product_types" not in updates["properties"]
    assert "interaction" not in schema["properties"]["dialogue"]["properties"]


def test_confirmed_context_uses_semantic_count_for_a_nonlegacy_resize_phrase() -> None:
    message = "清单补成四样"
    state = AgentRunState(
        run_id=RUN_ID, user_message=message, task_mode="shopping", shopping_v2=True,
    )
    state.dialogue = authoritative(message)
    state.dialogue.validate_metadata(metadata(message, requested_count=4))
    text = ContextBuilder().build(state, ()).model_dump_json()
    assert '\\"requested_count\\": 4' in text


def test_explicit_count_cancellation_is_quoted_and_not_repopulated_from_a_legacy_hint() -> None:
    message = "推荐三件，然后不固定数量了"
    state = AgentRunState(
        run_id=RUN_ID, user_message=message, task_mode="shopping", shopping_v2=True,
    )
    state.dialogue = authoritative(message)
    state.dialogue.validate_metadata(metadata(message, requested_count=3))
    state.dialogue.validate_metadata({
        "updates": {"requested_count": None}, "evidence": {"requested_count": "不固定数量了"},
    })
    assert state.dialogue.requested_count is None
    text = ContextBuilder().build(state, ()).model_dump_json()
    assert '\\"requested_count\\": null' in text
