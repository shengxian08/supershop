# ruff: noqa: RUF001
"""Selection quantity and localized replacement are different user requests."""

import json

import pytest

from ecommerce_agent.agent.models.contracts import SystemMessage
from ecommerce_agent.agent.models.dialogue import requested_recommendation_count
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.presentation.models import Presentation
from tests.agent.runtime.test_context import RUN_ID
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation
from tests.agent.runtime.test_shopping_quality_recovery_v8 import _history


@pytest.mark.parametrize(
    "message,count",
    [
        ("先缩到两件，保留适合工作的推荐方向", 2),
        ("给我三项推荐", 3),
        ("推荐三种东西", 3),
        ("帮选两副耳机", 2),
        ("名单中间那件另选一件，其余两件沿用", None),
        ("第二项重新选一件，其余保持不变", None),
        ("最后那款另选一件，其他不变", None),
        ("末尾那款另选一件，其他不变", None),
        ("把第一款换掉，另选一件，其余两件照旧", None),
        ("把第一款换掉，给我一件替代品，其他两件保留", None),
        ("换一批，给我两件", 2),
        ("把第一款换掉，再把整份清单缩到两件", 2),
    ],
)
def test_full_list_quantity_does_not_count_the_single_replacement(
    message: str, count: int | None,
) -> None:
    assert requested_recommendation_count(message) == count


@pytest.mark.parametrize("message", [
    "名单中间那件另选一件，其余两件沿用",
    "清单第2项换成别的，第1和第3项照旧",
    "新名单第二项换一下，前后两项保留",
    "第二款换一个，其他不变",
])
@pytest.mark.parametrize("indices,valid", [((0, 3, 2), True), ((3, 0, 2), False)])
def test_local_replacement_preserves_other_ids_and_whole_list_size(
    message: str, indices: tuple[int, ...], valid: bool,
) -> None:
    saved = _history()
    result = observation()
    products = json.loads(result.model_dump_json())["output"]["items"]
    answer = json.dumps({
        "intent": "revise_recommendation", "outcome": "answer", "content": "供你参考。",
        "recommendations": [
            {"product_id": str(IDS[i]), "reason": f"公开名称为{products[i]['name']}。",
             "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.name"}]}
            for i in indices
        ],
    }, ensure_ascii=False)
    _, block = verify_shopping_answer(
        answer, (result,), intent="revise_recommendation", constraints={},
        user_message=message, previous=Presentation(blocks=(saved,)),
    )
    assert (block.data.outcome == "verified") is valid, block.data.issues


@pytest.mark.parametrize("message,indices,valid", [
    ("最后那款另选一件，其他不变", (0, 1, 3), True),
    ("末尾那款另选一件，其他不变", (0, 1, 3), True),
    ("换最后两款，第一款不变", (0, 1, 3), False),
    ("中间两件换掉，其他不变", (0, 3, 2), False),
    ("把第一款换掉，再把整份清单缩到两件", (3, 1), True),
    ("把第一款换掉，再把整份清单缩到两件", (0, 3), False),
    ("把第三款换掉，再把整份清单缩到两件", (0, 3), False),
    ("把第一款换掉，另选一件，其余两件照旧", (3,), False),
    ("把第一款换掉，另选一件，其余两件照旧", (3, 1, 2), True),
    ("把第一款换掉，给我一件替代品，其他两件保留", (3,), False),
    ("把第一款换掉，给我一件替代品，其他两件保留", (3, 1, 2), True),
    ("第一款换掉，推荐一件替代它，其他两款不变", (3,), False),
    ("第一款换掉，推荐一件替代它，其他两款不变", (3, 1, 2), True),
    ("第一款换掉，改成一件替代品，其他两件保留", (3,), False),
    ("换第一款，整份清单缩到两件，但其余两款保持不变", (3, 1), False),
])
def test_relative_and_combined_replacements_do_not_certify_wrong_scope(
    message: str, indices: tuple[int, ...], valid: bool,
) -> None:
    saved = _history()
    result = observation()
    products = json.loads(result.model_dump_json())["output"]["items"]
    answer = json.dumps({
        "intent": "revise_recommendation", "outcome": "answer", "content": "供你参考。",
        "recommendations": [
            {"product_id": str(IDS[i]), "reason": f"公开名称为{products[i]['name']}。",
             "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.name"}]}
            for i in indices
        ],
    }, ensure_ascii=False)
    _, block = verify_shopping_answer(
        answer, (result,), intent="revise_recommendation", constraints={},
        user_message=message, previous=Presentation(blocks=(saved,)),
    )
    assert (block.data.outcome == "verified") is valid, block.data.issues


def test_v2_context_exposes_verified_state_and_requires_first_semantic_decision() -> None:
    state = AgentRunState(
        run_id=RUN_ID, user_message="说说这些选择与工作的关系", task_mode="shopping",
        shopping_v2=True,
    )
    state.dialogue = DialogueDecision(
        state.user_message, "shopping", SessionReferences(), shopping_v2=True,
    )
    state.dialogue.activate_semantic_authority()
    request = ContextBuilder().build(state, ())
    system = request.messages[0]
    assert isinstance(system, SystemMessage)
    text = system.content
    assert '"intent_hint"' not in text and '结构为{outcome,' in text
    assert "首轮dialogue必须含intent、updates、evidence" in text
    assert '"semantic_confirmed": false' in text and '"intent": null' in text
    assert "必须附dialogue" in text
