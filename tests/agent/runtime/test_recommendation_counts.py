# ruff: noqa: RUF001
"""Shared cardinality and intent regressions from development conversation review."""

import json

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from tests.agent.runtime.test_replay_constraints import office, search
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation


@pytest.mark.parametrize(
    "text,count",
    [
        ("推荐两样", 2),
        ("给工位添两样东西", 2),
        ("改为两款并说明理由", 2),
        ("只留两款", 2),
        ("只给我三件", 3),
        ("给我三款200元以内的办公用品", 3),
        ("推荐三款，每款给一个理由", 3),
        ("先推荐三件，改为两样", 2),
        ("帮我挑十二款", 12),
        ("推荐库存至少三件的商品", None),
        ("库存还有两件吗", None),
        ("每款给我一个理由", None),
        ("给我两个推荐理由", None),
        ("解释当前三款，不要重新选", None),
        ("不要推荐三款，解释之前的选择", None),
        ("解释你推荐三款的理由", None),
        ("为什么只留两款", None),
    ],
)
def test_requested_count_distinguishes_choices_from_other_numbers(
    text: str, count: int | None
) -> None:
    from ecommerce_agent.agent.models.dialogue import requested_recommendation_count

    assert requested_recommendation_count(text) == count


@pytest.mark.parametrize(
    "text,intent",
    [
        ("推荐两样并说明理由", "recommend"),
        ("给工位添两样东西，解释选择原因", "recommend"),
        ("改为两款并说明理由", "revise_recommendation"),
        ("只留两样并解释", "revise_recommendation"),
        ("解释当前三款，不要重新选", "explain_recommendation"),
        ("解释一下这几件", "explain_recommendation"),
        ("推荐办公用品并解释理由", "recommend"),
        ("请帮我挑选办公用品，解释选择依据", "recommend"),
        ("解释你推荐三款的理由", "explain_recommendation"),
        ("选第二款，查看详情", "product_detail"),
        ("选择商品，查看详情", "product_detail"),
    ],
)
def test_explicit_choice_and_revision_take_precedence_over_explanation(
    text: str,
    intent: str,
) -> None:
    decision = DialogueDecision(text, "shopping", office(), shopping_v2=True)
    assert decision.intent == intent


@pytest.mark.parametrize(
    "text",
    [
        "给我三款200元以内的办公用品",
        "200元以内",
        "不要耳机",
        "预算限制取消",
    ],
)
def test_explicit_choice_or_constraint_change_cannot_become_historical_explanation(
    text: str,
) -> None:
    decision = DialogueDecision(text, "shopping", office(), shopping_v2=True)
    decision.accept_answer_intent("explain_recommendation")
    assert decision.intent in {"recommend", "revise_recommendation"}


@pytest.mark.parametrize("text", ["推荐两样", "添两样东西", "改为两款并说明理由", "只留两款"])
@pytest.mark.parametrize("returned", [2, 3])
def test_verifier_uses_explicit_requested_cardinality(text: str, returned: int) -> None:
    names = ("随行保温杯", "香氛扩香器", "帆布收纳包")
    payload = json.dumps(
        {
            "outcome": "answer",
            "content": "这些是可供参考的日常用品。",
            "recommendations": [
                {
                    "product_id": str(IDS[i]),
                    "reason": f"公开名称为{names[i]}。",
                    "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.name"}],
                }
                for i in range(returned)
            ],
        },
        ensure_ascii=False,
    )
    _, block = verify_shopping_answer(
        payload,
        (observation(),),
        intent="recommend",
        constraints={},
        user_message=text,
    )
    assert (block.data.outcome == "verified") is (returned == 2)


@pytest.mark.parametrize(
    "term,canonical,kind,query",
    [
        ("杯子", "杯", "cup", "随行保温杯"),
        ("香薰", "香氛", "diffuser", "香氛扩香器"),
    ],
)
def test_postposed_alias_exclusion_clears_old_category_and_query(
    term: str,
    canonical: str,
    kind: str,
    query: str,
) -> None:
    refs = SessionReferences(selected_constraints={"product_type": kind, "query": query})
    decision = DialogueDecision(f"{term}还是不要", "shopping", refs, shopping_v2=True)
    assert decision.constraints["exclude_terms"] == [canonical]
    assert "product_type" not in decision.constraints and "query" not in decision.constraints
    args = decision.prepare(search(query=query, product_type=kind)).arguments
    assert not args.get("query") and not args.get("product_type")
    payload = json.dumps(
        {
            "outcome": "answer",
            "content": "供你参考。",
            "recommendations": [
                {
                    "product_id": str(IDS[0 if kind == "cup" else 1]),
                    "reason": f"公开名称为{query}。",
                    "fact_refs": [
                        {
                            "tool_call_id": "search",
                            "path": f"items.{0 if kind == 'cup' else 1}.name",
                        }
                    ],
                }
            ],
        },
        ensure_ascii=False,
    )
    _, block = verify_shopping_answer(
        payload,
        (observation(),),
        intent="recommend",
        constraints={"exclude_terms": [canonical]},
    )
    assert block.data.outcome == "unknown"
