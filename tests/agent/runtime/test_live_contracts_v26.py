# ruff: noqa: RUF001
"""Public V25 outputs expose false rejection and progress/oracle gaps."""

import json
from pathlib import Path
from typing import Any

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_comparison_answers_v23 import TEXT, answer, compare_run
from tests.agent.runtime.test_read_authority_v25 import read_decision, record_read
from tests.agent.runtime.test_runtime import RUN_ID

FIXTURES = json.loads((Path(__file__).parent / "fixtures/v25_visible_contract_failures.json")
                     .read_text(encoding="utf-8"))


def comparison(case: int, response: int) -> tuple[str, Any]:
    row = FIXTURES[case]
    request = ToolCallRequest.model_validate(row["request"])
    observation = ToolSuccess(tool_call_id=request.tool_call_id, tool_name=request.name,
        output=to_json_object({"items": row["products"], "has_more": False}))
    content = [r["content"] for r in row["responses"] if r["kind"] == "answer"][response]
    payload = json.loads(content)
    payload.pop("dialogue", None)  # Runtime accepts semantic metadata before fact verification.
    content = json.dumps(payload, ensure_ascii=False)
    return content, verify_shopping_comparison(
        content, (observation,), constraints=row["constraints"],
        preference_fields=tuple(row["preference_fields"]), user_message=row["message"],
        requests=(request,),
    )


@pytest.mark.parametrize("case,response", [(1, 0), (1, 1), (2, 0)])
def test_grounded_public_comparisons_keep_the_original_natural_answer(
    case: int, response: int,
) -> None:
    source, (text, block) = comparison(case, response)
    assert text == json.loads(source)["content"]
    assert block.data.outcome == "verified" and not block.data.issues
    assert block.data.answer_origin == "grounded"


def test_historical_unknown_compatibility_is_not_an_unsupported_compatibility_promise() -> None:
    row = FIXTURES[0]
    content = row["responses"][0]["content"]
    payload = json.loads(content)
    payload.pop("dialogue", None)
    content = json.dumps(payload, ensure_ascii=False)
    text, block = verify_shopping_answer(
        content, (), intent="explain_recommendation", constraints=row["constraints"],
        preference_fields=tuple(row["preference_fields"]), user_message=row["message"],
        previous=Presentation.model_validate(row["previous"]), run_id=RUN_ID,
    )
    assert text == json.loads(content)["content"]
    assert block.data.answer_origin == "grounded" and not block.data.issues


def test_explicit_default_answer_scope_keeps_completed_read_binding() -> None:
    decision = read_decision("推荐三款办公商品")
    decision.confirm_read_intent("recommend")
    request = decision.prepare(ToolCallRequest(tool_call_id="search",
                                              name="search_products_filtered", arguments={}))
    observations = record_read(decision, request, {"items": [], "has_more": False})
    decision.confirm_read_intent("recommend", answer_scope="recommendations")
    plan = decision.plan(RUN_ID, observations=observations)
    assert plan is not None and plan.status == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("unsupported", [
    "如果需要降噪，若预算有限，可以考虑轻行头戴耳机。",
    "如果需要降噪，优先考虑旅途头戴耳机，若预算有限，可以考虑轻行头戴耳机。",
    "若以降噪为主，可以考虑旅途头戴耳机，若以预算为主，可以考虑轻行头戴耳机。",
    "差价与取向清晰：轻行头戴耳机售价并非249元。",
    "差价与取向清晰：轻行头戴耳机售价249元/克。",
    "差价与取向清晰：轻行头戴耳机Pro售价249元。",
])
async def test_nested_requirements_and_unverified_heading_prices_remain_rejected(
    unsupported: str,
) -> None:
    result, block, provider, _ = await compare_run(answer(TEXT + unsupported), answer())
    assert result.answer == TEXT and not block.data.issues
    assert len(provider.requests) == 3
