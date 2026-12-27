# ruff: noqa: RUF001
"""Regression coverage from the October 13 shopping conversation."""

import json
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import SystemMessage
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.agent.runtime.task_results import verify_task_answer
from ecommerce_agent.tools.contracts import ToolDefinition, ToolSuccess, to_json_object

PRODUCTS = [
    ("d4000000-0000-4000-8000-000000000001", "随行保温杯", 9900),
    ("d4000000-0000-4000-8000-000000000002", "香氛扩香器", 14900),
    ("d4000000-0000-4000-8000-000000000003", "帆布收纳包", 11900),
    ("d4000000-0000-4000-8000-000000000004", "折叠雨伞", 7900),
    ("d4000000-0000-4000-8000-000000000005", "无线充电支架", 13900),
]


def search() -> ToolSuccess:
    return ToolSuccess(
        tool_call_id="search",
        tool_name="search_products_filtered",
        output=to_json_object(
            {
                "items": [
                    {
                        "product_id": id_,
                        "name": name,
                        "price_minor": price,
                        "currency": "CNY",
                        "available": 24,
                    }
                    for id_, name, price in PRODUCTS
                ],
                "has_more": False,
            }
        ),
    )


def envelope(**extra: object) -> str:
    return json.dumps(
        {
            "outcome": "answer",
            "content": "根据你的喜好推荐无线支架，免费送货。",
            "facts": [{"tool_call_id": "search", "path": "items.0.price_minor", "value": 9900}],
            "next_question": "use_case",
            **extra,
        },
        ensure_ascii=False,
    )


def test_general_catalog_recommendation_has_several_grounded_choices() -> None:
    text, block = verify_task_answer("shopping", envelope(), (search(),), intent="recommend")
    assert sum(name in text for _, name, _ in PRODUCTS) == 3
    assert "99.00" in text and "149.00" in text and "119.00" in text
    assert "游戏" not in text and text.count("？") == 1
    assert "免费送货" not in text and "根据你的喜好" not in text
    assert any(f.value == 14900 for f in block.data.facts)


def test_requested_personalization_admits_missing_preferences() -> None:
    text, _ = verify_task_answer(
        "shopping",
        envelope(next_question=None),
        (search(),),
        intent="recommend",
        user_message="根据我的喜好来推荐几个产品",
    )
    assert "还不了解你的具体喜好" in text
    assert text.count("？") == 1


def test_non_json_personalization_fallback_asks_one_preference_question() -> None:
    text, block = verify_task_answer(
        "shopping",
        "根据你的喜好推荐无线充电支架。",
        (search(),),
        intent="recommend",
        user_message="根据我的喜好来推荐几个产品",
        constraints_override={},
    )
    assert "还不了解你的具体喜好" in text
    assert sum(name in text for _, name, _ in PRODUCTS) == 3
    assert text.count("？") == 1
    assert block.data.next_question == "use_case"
    assert block.data.issues and block.data.outcome == "verified"


@pytest.mark.parametrize("question", ["selection", "constraints"])
def test_personalization_replaces_irrelevant_model_question_with_preference_question(
    question: str,
) -> None:
    text, block = verify_task_answer(
        "shopping",
        envelope(next_question=question),
        (search(),),
        intent="recommend",
        user_message="根据我的喜好来推荐几个产品",
        constraints_override={},
    )
    assert text.count("？") == 1
    assert "哪类商品或使用场景" in text
    assert block.data.next_question == "use_case" and not block.data.issues


@pytest.mark.parametrize("known_budget", [False, True])
def test_non_json_recommendation_fallback_does_not_add_unnecessary_question(
    known_budget: bool,
) -> None:
    text, block = verify_task_answer(
        "shopping",
        "这是推荐结果。",
        (search(),),
        intent="recommend",
        user_message="根据我的喜好推荐几个" if known_budget else "推荐几个产品",
        constraints_override={"max_price_minor": 12000, "currency": "CNY"} if known_budget else {},
    )
    assert "？" not in text and block.data.next_question is None
    if known_budget:
        assert "还不了解你的具体喜好" not in text
        assert "香氛扩香器" not in text and "无线充电支架" not in text


@pytest.mark.parametrize("only_candidate", [False, True])
def test_single_recommendation_admits_missing_preferences(only_candidate: bool) -> None:
    observed = search()
    if only_candidate:
        observed = ToolSuccess(
            tool_call_id="search",
            tool_name="search_products_filtered",
            output=to_json_object(
                {
                    "items": [
                        {
                            "product_id": PRODUCTS[0][0],
                            "name": PRODUCTS[0][1],
                            "price_minor": PRODUCTS[0][2],
                            "currency": "CNY",
                            "available": 24,
                        }
                    ],
                    "has_more": False,
                }
            ),
        )
    text, _ = verify_task_answer(
        "shopping",
        envelope(next_question=None),
        (observed,),
        intent="recommend",
        user_message="根据我的喜好推荐几个产品" if only_candidate else "根据我的喜好推荐一款产品",
    )
    assert sum(name in text for _, name, _ in PRODUCTS) == 1
    assert "还不了解你的具体喜好" in text
    assert text.count("？") == 1


def test_single_recommendation_keeps_known_preferences_without_asking_again() -> None:
    text, _ = verify_task_answer(
        "shopping",
        envelope(next_question="budget"),
        (search(),),
        intent="recommend",
        user_message="根据我的喜好推荐一款产品",
        constraints_override={"max_price_minor": 10000, "currency": "CNY"},
    )
    assert "还不了解你的具体喜好" not in text
    assert "随行保温杯" in text and "99.00" in text
    assert text.count("？") == 0


@pytest.mark.parametrize(
    "message,count",
    [
        ("给我两款", 2),
        ("推荐一款", 1),
        ("推荐几个产品", 3),
        ("推荐 4 款商品", 4),
    ],
)
def test_respects_how_many_products_user_requested(message: str, count: int) -> None:
    text, _ = verify_task_answer(
        "shopping",
        envelope(),
        (search(),),
        intent="recommend",
        user_message=message,
    )
    assert sum(name in text for _, name, _ in PRODUCTS) == count


@pytest.mark.parametrize("message", ["推荐12款商品", "推荐十款商品"])
def test_large_recommendation_count_uses_available_candidates_without_matching_last_digit(
    message: str,
) -> None:
    text, _ = verify_task_answer(
        "shopping",
        envelope(),
        (search(),),
        intent="recommend",
        user_message=message,
    )
    assert sum(name in text for _, name, _ in PRODUCTS) == len(PRODUCTS)
    assert "这5款商品" in text


def test_known_budget_is_preserved_in_multiple_recommendations() -> None:
    text, _ = verify_task_answer(
        "shopping",
        envelope(),
        (search(),),
        intent="recommend",
        user_message="根据我的喜好再推荐几个",
        constraints_override={"max_price_minor": 12000, "currency": "CNY"},
    )
    assert "还不了解你的具体喜好" not in text
    assert "随行保温杯" in text and "帆布收纳包" in text and "折叠雨伞" in text
    assert "香氛扩香器" not in text and "无线充电支架" not in text


def test_failed_recommendation_claim_does_not_restore_unsupported_product() -> None:
    text, _ = verify_task_answer(
        "shopping",
        envelope(recommended_product_id="d4000000-0000-4000-8000-000000000099"),
        (search(),),
        intent="recommend",
        user_message="推荐几个",
    )
    assert "未获得本次查询支持" in text


@pytest.mark.parametrize("name", ["无线充电支架", "折叠雨伞", "随行保温杯"])
def test_product_question_matches_category(name: str) -> None:
    detail = ToolSuccess(
        tool_call_id="detail",
        tool_name="get_product_detail",
        output={
            "product_id": PRODUCTS[0][0],
            "name": name,
            "price_minor": 9900,
            "currency": "CNY",
            "available": 24,
        },
    )
    text, _ = verify_task_answer("shopping", envelope(facts=[]), (detail,), intent="recommend")
    assert "游戏" not in text and "办公还是" not in text
    assert text.count("？") == 1


def test_description_is_not_repeated_as_both_fact_and_intro() -> None:
    description = "方便收纳的轻巧雨伞。"
    detail = ToolSuccess(
        tool_call_id="detail",
        tool_name="get_product_detail",
        output={
            "product_id": PRODUCTS[3][0],
            "name": PRODUCTS[3][1],
            "price_minor": 7900,
            "currency": "CNY",
            "available": 24,
            "description": description,
        },
    )
    text, _ = verify_task_answer("shopping", envelope(facts=[]), (detail,), intent="product_detail")
    assert text.count(description) == 1


def test_empty_cart_does_not_override_current_product_observation() -> None:
    cart = ToolSuccess(
        tool_call_id="cart", tool_name="get_cart", output=to_json_object({"items": []})
    )
    text, block = verify_task_answer("shopping", envelope(), (search(), cart), intent="recommend")
    assert "没有找到" not in text and "放宽" not in text
    assert block.data.outcome == "verified"


def test_capability_prompt_describes_only_available_demo_purchase() -> None:
    state = AgentRunState(run_id=UUID(PRODUCTS[0][0]), user_message="你有什么功能？")
    tool = ToolDefinition(
        name="portfolio_buy_now",
        description="Demo purchase",
        input_schema=to_json_object({"type": "object"}),
    )
    prompt = ContextBuilder().build(state, (tool,)).messages[0]
    assert isinstance(prompt, SystemMessage)
    assert "模拟" in prompt.content and "portfolio_buy_now" in prompt.content
    assert "错误码" in prompt.content


def test_disabling_task_memory_clears_product_focus() -> None:
    state = AgentRunState(
        run_id=UUID(PRODUCTS[0][0]),
        user_message="这件商品",
        references=SessionReferences(
            product_ids=(UUID(PRODUCTS[1][0]),),
            focused_product_id=UUID(PRODUCTS[1][0]),
        ),
    )
    request = ContextBuilder(task_memory_enabled=False).build(state, ())
    assert request.references.focused_product_id is None
