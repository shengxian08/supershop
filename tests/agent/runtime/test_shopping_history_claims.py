# ruff: noqa: RUF001
"""A single saved selection cannot prove an earlier before/after transition."""

import json

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.models import Presentation
from tests.agent.runtime.test_shopping_quality_recovery_v8 import _history


@pytest.mark.parametrize("claim", [
    "前两件按你的要求保留，第二件原为帆布收纳包，现换成香氛扩香器。",
    "保留了前两款，替换了第三款。",
    "第二款原来是帆布收纳包，现在是香氛扩香器。",
])
def test_unproven_selection_transition_uses_grounded_history(claim: str) -> None:
    previous = _history()
    text, block = verify_shopping_answer(
        json.dumps({"intent": "explain_recommendation", "outcome": "answer",
                    "content": claim, "facts": [], "recommendations": []}, ensure_ascii=False),
        (), intent="explain_recommendation", constraints={}, user_message="为什么这样选？",
        previous=Presentation(blocks=(previous,)),
    )
    assert block.data.outcome == "verified"
    assert block.data.answer_origin == "fallback" and block.data.issues
    assert claim not in text
    assert block.data.recommendations == previous.data.recommendations
    assert all(item.reason in text for item in previous.data.recommendations)


def test_ordinary_saved_use_case_explanation_remains_natural() -> None:
    previous = _history()
    content = "随行保温杯的公开资料是日常携带，帆布收纳包的公开介绍是收纳随身小物。"
    text, block = verify_shopping_answer(
        json.dumps({"intent": "explain_recommendation", "outcome": "answer",
                    "content": content, "facts": [], "recommendations": []}, ensure_ascii=False),
        (), intent="explain_recommendation", constraints={}, user_message="为什么这样选？",
        previous=Presentation(blocks=(previous,)),
    )
    assert block.data.outcome == "verified" and not block.data.issues
    assert text == content and block.data.answer_origin == "grounded"
