"""A request not to infer a need is not evidence of that need or its absence."""
# ruff: noqa: RUF001
import json

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.user_context_claims import unsupported_user_context
from tests.agent.runtime.test_activity_attribution_v51 import FIXTURE, previous, verifier_payload

SOURCES = ("我目前主要是用来办公，有哪些推荐的办公用品吗？", "请不要认为我需要听音。")


def test_reviewer_attribution_denial_supports_neither_positive_nor_negative_need() -> None:
    assert unsupported_user_context(verifier_payload()["content"], (*SOURCES, "为什么推荐这些？"))
    assert unsupported_user_context("你不需要听音。", SOURCES)


def test_real_final_with_controlled_denial_history_keeps_only_grounded_explanations() -> None:
    saved, old = previous()
    payload = verifier_payload()
    text, checked = verify_shopping_answer(json.dumps(payload, ensure_ascii=False), (),
        intent="explain_recommendation", constraints=old.constraints,
        preference_fields=old.preference_fields, previous=saved,
        user_message=FIXTURE["user_texts"][-1], user_history=SOURCES,
        structured_explanation_requested=True)
    assert payload["content"] not in text and checked.data.outcome == "verified"
    assert checked.data.recommendation_source_run_id == old.recommendation_source_run_id
    assert checked.data.facts == old.facts
    assert [r.product_id for r in checked.data.recommendations] == [
        r.product_id for r in old.recommendations]
    assert all(item["reason"] in text for item in payload["recommendations"])


@pytest.mark.parametrize(("sources", "claim", "unsupported"), [
    (("我需要听音。", "请不要认为我需要听音。"), "你的听音需求已记录。", True),
    (("我需要听音。", "请不要假设我需要听音。"), "你的听音需求已记录。", True),
    (("我需要听音。", "如果我没说过我需要听音，再确认。"), "你的听音需求已记录。", False),
    (("我需要听音。", "朋友说不要认为我需要听音。"), "你的听音需求已记录。", False),
    (("我不需要听音。", "请不要认为我不需要听音。"), "你不需要听音。", True),
])
def test_attribution_denial_ownership_and_conditional_scope(
    sources: tuple[str, ...], claim: str, unsupported: bool,
) -> None:
    assert unsupported_user_context(claim, sources) is unsupported
