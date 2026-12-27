# ruff: noqa: RUF001
"""Independent negative conditions survive a later release of a positive requirement."""

from ecommerce_agent.agent.models.references import SessionReferences
from tests.agent.runtime.test_replay_constraints import search
from tests.agent.runtime.test_semantic_authority_v16 import authoritative
from tests.agent.runtime.test_semantic_evidence_source_v18 import sourced


def test_releasing_positive_wearing_requirement_preserves_independently_saved_exclusion() -> None:
    initial = authoritative(
        "推荐两款头戴式耳机，每款400元以内，不接受入耳式", SessionReferences(),
    )
    initial.prepare(search(dialogue=sourced(
        product_type="headphones", wearing_style="over_ear",
        excluded_wearing_styles=["in_ear"], max_price_minor=40000,
        currency="CNY", requested_count=2,
    )))
    verified_memory = SessionReferences.model_validate({
        "selected_task": "shopping", "selected_constraints": initial.constraints,
        "preference_fields": tuple(initial.preference_fields),
    })
    subsequent = authoritative("取消正向佩戴方式要求，其它条件继续保留", verified_memory)
    prepared = subsequent.prepare(search(
        wearing_style="over_ear", dialogue=sourced(wearing_style=None),
    ))
    assert "wearing_style" not in subsequent.constraints
    assert "wearing_style" not in prepared.arguments
    assert subsequent.constraints["excluded_wearing_styles"] == ["in_ear"]
    assert prepared.arguments["excluded_wearing_styles"] == ("in_ear",)
    assert subsequent.constraints["max_price_minor"] == 40000
