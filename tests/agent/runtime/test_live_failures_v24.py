# ruff: noqa: RUF001
"""Frozen V23 failures: Boolean predicates, derived facts, and synthesis scope."""

import json

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.models.contracts import ModelToolCall
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolError, ToolFailure
from tests.agent.runtime.test_comparison_answers_v23 import (
    NAMES,
    TEXT,
    answer,
    compare_run,
    observed,
    products,
)
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID
from tests.agent.runtime.test_semantic_authority_v16 import authoritative
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation
from tests.agent.runtime.test_shopping_dialogue_v2 import answer as recommendation_answer
from tests.agent.runtime.test_shopping_reason_claims_v14 import _verify


@pytest.mark.parametrize("known", [False, True, None])
@pytest.mark.parametrize("phrase", ["降噪为明确不支持。", "降噪列为不支持。",
                                    "降噪明确标注为不支持。", "降噪已明确标注为不支持。"])
def test_local_negative_boolean_adverbs_keep_sourced_polarity(
    known: bool | None, phrase: str,
) -> None:
    _, data = _verify(phrase, name="演示耳机", description="演示规格。",
                      specifications={"source": "published", "noise_cancelling": known})
    assert (data.outcome == "verified") is (known is False)


@pytest.mark.parametrize("known", [False, True, None])
def test_missing_noise_mention_is_not_equivalent_to_published_false(known: bool | None) -> None:
    text, data = _verify("未提及降噪。", name="演示耳机", description="演示规格。",
                      specifications={"source": "published", "noise_cancelling": known})
    assert data.outcome == "verified"
    if known is None:
        assert "未提及降噪" in text and not data.issues
    else:
        assert "未提及降噪" not in text and data.issues
        assert ("不支持降噪" in text) is (known is False)
        assert any(ref.path.endswith("specifications.noise_cancelling")
                   for ref in data.recommendations[0].fact_refs)


@pytest.mark.asyncio
@pytest.mark.parametrize("difference", [
    "两者价格相差100.00元。",
    f"{NAMES[0]}的单价比{NAMES[1]}低100元。",
    f"{NAMES[1]}的单价比{NAMES[0]}高100元。",
    f"{NAMES[0]}比{NAMES[1]}便宜100元。",
    f"{NAMES[0]}比{NAMES[1]}轻55克。",
    f"{NAMES[1]}比{NAMES[0]}重55克。",
    f"{NAMES[1]}续航比{NAMES[0]}长16小时。",
    "两款续航相差16小时。", "重量相差55g。", "重量相差0.055kg。",
    f"{NAMES[0]}与{NAMES[1]}的价格相差100元。",
    f"本次对比按{NAMES[0]}249元的售价说明。",
])
async def test_pairwise_differences_use_current_source_values(difference: str) -> None:
    text = TEXT + difference
    result, block, provider, _ = await compare_run(answer(text))
    assert result.answer == text and not block.data.issues and len(provider.requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("difference", [
    "价格相差210元。", "重量相差56克。", "续航相差17小时。",
    f"{NAMES[0]}单价比{NAMES[1]}高100元。",
    f"{NAMES[0]}比{NAMES[1]}重55克。",
    f"{NAMES[0]}续航比{NAMES[1]}长16小时。",
    "价格相差55克。", "重量相差100元。", "续航相差16元。",
    "价格并不相差100元。", "价格相差100美元。",
    f"{NAMES[0]}重量比{NAMES[1]}续航轻55克。",
    f"星河头戴耳机比{NAMES[1]}便宜100元。",
    f"星河头戴耳机与{NAMES[0]}的价格相差100元。",
    f"{NAMES[0]}、{NAMES[1]}和星河头戴耳机的价格相差100元。",
    "两款差价55克。", "两款差价16小时。",
    f"{NAMES[1]}比{NAMES[0]}贵100元/克。",
    f"{NAMES[1]}比{NAMES[0]}贵100元每克。",
])
async def test_wrong_arithmetic_subject_units_or_polarity_cannot_be_preserved(
    difference: str,
) -> None:
    result, block, provider, _ = await compare_run(answer(TEXT + difference), answer())
    assert result.answer == TEXT and not block.data.issues and len(provider.requests) == 3


@pytest.mark.parametrize("change", ["source", "currency", "unknown", "third"])
def test_pairwise_difference_needs_a_complete_same_unit_named_pool(change: str) -> None:
    rows = products()
    if change == "source":
        rows[0]["specifications"] = {"weight_g": 210}
    elif change == "currency":
        rows[1]["currency"] = "USD"
    elif change == "unknown":
        rows[0]["specifications"] = {"source": "published", "weight_g": None}
    else:
        rows.append(dict(rows[0], product_id="d5000000-0000-4000-8000-000000000003",
                         name="第三候选"))
    facts = [{"tool_call_id": "compare", "path": f"items.{i}.name", "value": r["name"]}
             for i, r in enumerate(rows)]
    text = "，".join(str(r["name"]) for r in rows) + "。"
    text += "价格相差100元。" if change == "currency" else "重量相差55克。"
    _, block = verify_shopping_comparison(answer(text, facts=facts).content,
                                         (observed(rows),), constraints={})
    assert block.data.issues


@pytest.mark.parametrize("scope", ["本次目录里也没有这两类", "全店没有这些类别",
                                   "整个商品库中没有这两种商品"])
def test_filtered_candidates_do_not_prove_global_catalog_absence(scope: str) -> None:
    envelope = json.loads(recommendation_answer())
    summary = "已排除耳机和音箱，" + scope + "。"
    envelope["content"] = summary
    text, block = verify_shopping_answer(json.dumps(envelope, ensure_ascii=False), (observation(),),
        intent="recommend", constraints={"exclude_terms": ["耳机", "音箱"]})
    assert scope not in text and block.data.recommendations and block.data.issues
    assert block.data.recommendations[0].product_id == IDS[3]


@pytest.mark.parametrize("scope", ["本次筛选结果里没有这两类", "不能据此说明目录没有这两类"])
def test_candidate_scope_or_denial_of_global_absence_is_preserved(scope: str) -> None:
    envelope = json.loads(recommendation_answer())
    envelope["content"] = "已排除耳机和音箱，" + scope + "。"
    text, block = verify_shopping_answer(json.dumps(envelope, ensure_ascii=False), (observation(),),
        intent="recommend", constraints={"exclude_terms": ["耳机", "音箱"]})
    assert scope in text and not block.data.issues


def test_comparison_choice_advice_preserves_current_hard_budget() -> None:
    _, block = verify_shopping_comparison(answer().content, (observed(products()),),
                                         constraints={"currency": "CNY", "max_price_minor": 20000})
    assert block.data.issues and block.data.answer_origin == "fallback"


@pytest.mark.parametrize("requirement", ["full_name_exclusion", "required_feature"])
def test_comparison_advice_uses_original_identity_and_extra_hard_requirements(
    requirement: str,
) -> None:
    rows = products()
    rows[0]["name"] = NAMES[0] + "（合成样品）"
    facts = [{"tool_call_id": "compare", "path": f"items.{i}.name", "value": row["name"]}
             for i, row in enumerate(rows)]
    constraints: dict[str, JsonValue] = (
        {"exclude_terms": [rows[0]["name"]]} if requirement == "full_name_exclusion"
        else {"required_features": ["防蓝光认证编号"]}
    )
    _, block = verify_shopping_comparison(answer(facts=facts).content, (observed(rows),),
                                         constraints=constraints)
    assert block.data.issues and block.data.answer_origin == "fallback"


@pytest.mark.parametrize("enabled,mode", [(True, "complete"), (False, "complete"),
                                         (True, "failed"), (True, "compound"),
                                         (True, "inherited")])
def test_simple_completed_comparison_moves_to_synthesis_without_another_catalog_read(
    enabled: bool, mode: str,
) -> None:
    message = "比较这两款，然后查看第一款详情" if mode == "compound" else "比较这两款"
    state = AgentRunState(run_id=RUN_ID, user_message=message, task_mode="shopping",
                         shopping_v2=enabled)
    state.dialogue = authoritative(message)
    state.dialogue.validate_metadata({"intent": "compare", "updates": {}, "evidence": {}})
    state.interaction = InteractionDecision(message, "shopping", state.references,
                                            read_product_ordinals=enabled)
    if enabled:
        # V2 read goals are confirmed by the same semantic response as the intent.
        state.interaction.confirm_read_intent("compare", goals={"goals": [
            {"kind": "compare", "evidence": "比较这两款"},
            {"kind": "product_detail", "evidence": "查看第一款详情"},
        ]} if mode == "compound" else None)
    if mode == "inherited":
        state._inherited_observations.append(observed(products()))
    else:
        call = ModelToolCall(request=ToolCallRequest(
            tool_call_id="compare", name="compare_products", arguments={},
        ))
        state.record_tool_call(call, "compare", read_only=True)
        result = (ToolFailure(tool_call_id="compare", tool_name="compare_products",
                              error=ToolError(code="NOT_FOUND", message="未找到"))
                  if mode == "failed" else observed(products()))
        state.record_tool_result(result)
    request = ContextBuilder().build(state, (StubTool("compare_products").definition,))
    should_synthesize = enabled and mode == "complete"
    assert bool(request.tools) is not should_synthesize
