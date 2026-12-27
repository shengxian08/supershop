# ruff: noqa: RUF001
"""Canonical comparison answers must keep useful prose behind real fact checks."""

import json
from dataclasses import replace
from typing import cast
from uuid import UUID

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, SystemMessage
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.models import ProductComparisonBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS

NAMES = ("轻行头戴耳机", "旅途头戴耳机")
MESSAGE = "把第一款和第二款对比一下，主要办公，预算和续航有什么取舍？"
TEXT = (
    "轻行头戴耳机售价249元，重量210克，续航32小时，不支持降噪；"
    "旅途头戴耳机售价349元，重量265克，续航48小时，支持降噪。"
    "如果办公时预算有限，可以考虑轻行头戴耳机；"
    "如果办公时重视续航和降噪，可以考虑旅途头戴耳机。"
    "佩戴舒适度和通话效果尚未提供，不能据此保证久戴体验。"
)


def products() -> list[dict[str, JsonValue]]:
    return [{
        "product_id": str(IDS[index]), "sku": f"EAR-{index}", "name": name,
        "description": "用于筛选与比较的演示商品。", "price_minor": price,
        "currency": "CNY", "available": 8,
        "specifications": {"product_type": "headphones", "wearing_style": "over_ear",
                           "weight_g": weight, "battery_hours": battery,
                           "noise_cancelling": noise, "use_cases": ["office"],
                           "source": "synthetic demo specifications"},
    } for index, (name, price, weight, battery, noise) in enumerate([
        (NAMES[0], 24900, 210, 32, False), (NAMES[1], 34900, 265, 48, True),
    ])]


def answer(text: str = TEXT, **changes: object) -> ModelAnswer:
    facts = [{"tool_call_id": "compare", "path": f"items.{index}.{field}", "value": value}
             for index, row in enumerate(products())
             for field, value in [
                 ("name", row["name"]), ("price_minor", row["price_minor"]),
                 ("currency", row["currency"]),
             ]]
    for index, (weight, battery, noise) in enumerate([(210, 32, False), (265, 48, True)]):
        facts.extend({"tool_call_id": "compare", "path": f"items.{index}.specifications.{field}",
                      "value": value} for field, value in [
                          ("weight_g", weight), ("battery_hours", battery),
                          ("noise_cancelling", noise),
                      ])
    return ModelAnswer(content=json.dumps({"outcome": "answer", "content": text,
                                          "facts": facts, "recommendations": [],
                                          **changes}, ensure_ascii=False))


async def compare_run(
    *answers: ModelAnswer | ModelToolCall, enabled: bool = True,
    rows: list[dict[str, JsonValue]] | None = None,
    requested_ids: tuple[UUID, ...] = IDS[:2], candidates: tuple[UUID, ...] = IDS[:2],
    runtime_options: AgentRuntimeOptions | None = None,
) -> tuple[AgentRunSuccess, TaskOutcomeBlock, ScriptedModelProvider, StubTool]:
    tool = StubTool("compare_products", output=cast(dict[str, ToolJsonValue], {
        "items": rows if rows is not None else products(),
        "has_more": False, "observed_at": "2026-10-16T01:00:00Z",
    }))
    provider = ScriptedModelProvider([
        ModelToolCall(request=ToolCallRequest(tool_call_id="compare", name=tool.definition.name,
            arguments=to_json_object({"product_ids": [str(id_) for id_ in requested_ids],
                                     "dialogue": {
                                         "intent": "compare", "updates": {}, "evidence": {},
                                     }}))), *answers,
    ])
    agent = runtime(provider, tool, runtime_options=runtime_options)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=enabled)
    result = await agent.run(run_id=RUN_ID, user_message=MESSAGE, task_mode="shopping",
                             tool_context=TOOL_CONTEXT,
                             references=SessionReferences(candidate_product_ids=candidates))
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None, result
    block = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    return result, block, provider, tool


@pytest.mark.asyncio
async def test_canonical_comparison_preserves_grounded_tradeoffs_and_current_cards() -> None:
    result, block, provider, tool = await compare_run(answer())
    assert result.answer == TEXT
    assert block.data.summary == TEXT and not block.data.issues
    assert block.data.intent == "compare" and not block.data.recommendations
    assert block.data.outcome == "verified" and block.data.answer_origin == "grounded"
    assert block.data.free_text_support == "unverified"
    assert len(provider.requests) == 2 and len(tool.calls) == 1
    assert result.presentation is not None
    cards = [b for b in result.presentation.blocks if isinstance(b, ProductComparisonBlock)]
    assert len(cards) == 1 and tuple(p.product_id for p in cards[0].data.items) == IDS[:2]
    assert any(f.path == "items.1.specifications.noise_cancelling" and f.value is True
               for f in block.data.facts)


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase", [
    "轻行头戴耳机更轻、更便宜；旅途头戴耳机续航更长。",
    "轻行头戴耳机重量最轻、价格最低；旅途头戴耳机续航最长。",
])
async def test_derived_comparisons_require_actual_current_pool_values(phrase: str) -> None:
    text = phrase + TEXT
    result, block, provider, _ = await compare_run(answer(text))
    assert result.answer == text and not block.data.issues
    assert len(provider.requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("unsafe", [
    TEXT.replace("249元", "349元", 1),
    TEXT.replace("210克", "265克", 1),
    TEXT.replace("不支持降噪", "支持降噪", 1),
    TEXT + "轻行头戴耳机更重。",
    TEXT + "旅途头戴耳机更便宜。",
    TEXT + "轻行头戴耳机续航更长。",
    TEXT + "轻行头戴耳机更小巧。",
    TEXT + "轻行头戴耳机完全静音。",
    TEXT + "轻行头戴耳机通过护眼认证。",
    TEXT + "轻行头戴耳机兼容所有电脑。",
    TEXT + "两款降噪功能均未知。",
    TEXT + "重量和续航两款均尚未提供。",
    TEXT + "已经为你下单。",
    TEXT.replace(NAMES[1], "桌面机械键盘"),
    TEXT + "轻行头戴耳机的佩戴方式为入耳式。",
    TEXT + "轻行头戴耳机的佩戴方式尚未提供。",
    TEXT + "如果需要降噪，可以考虑轻行头戴耳机。",
    TEXT + "轻行头戴耳机售价999元（舒适度未知）。",
    TEXT + "轻行头戴耳机售价999元同时舒适度未知。",
    TEXT + "轻行头戴耳机现货999件。",
    TEXT + "轻行头戴耳机已售罄。",
    TEXT + "轻行头戴耳机库存未提供。",
    TEXT + "轻行头戴耳机的公开规格明确适合运动。",
    TEXT + "另外推荐星河头戴耳机。",
    TEXT + "旅途头戴耳机并不更贵。",
    TEXT + "轻行头戴耳机是全世界最便宜的耳机。",
    TEXT + "另外推荐轻行头戴耳机和星河头戴耳机。",
    TEXT + "轻行头戴耳机售价CNY 999（舒适度未知）。",
    TEXT + "轻行头戴耳机售价999（舒适度未知）。",
    TEXT + "轻行头戴耳机通过护眼认证（舒适度未知）。",
    TEXT + "轻行头戴耳机支持防水（舒适度未知）。",
    TEXT + "如果需要降噪但不看重价格，可以考虑轻行头戴耳机。",
    TEXT + "轻行头戴耳机并非头戴式。",
    TEXT + "轻行头戴耳机并非有货。",
    TEXT + "轻行头戴耳机通过安全认证（舒适度未知）。",
    TEXT + "轻行头戴耳机通话清晰（舒适度未知）。",
])
async def test_unsupported_comparison_receives_one_shared_repair(unsafe: str) -> None:
    result, block, provider, tool = await compare_run(answer(unsafe), answer())
    assert result.answer == TEXT and not block.data.issues
    assert len(provider.requests) == 3 and len(tool.calls) == 1
    assert not provider.requests[-1].tools
    feedback = provider.requests[-1].messages[0]
    assert isinstance(feedback, SystemMessage) and "比较" in feedback.content


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_claim", [
    {"tool_call_id": "compare", "path": "items.0.price_minor", "value": 34900},
    {"tool_call_id": "compare", "path": "items.0.specifications.weight_g", "value": None},
    {"tool_call_id": "prior-run", "path": "items.0.price_minor", "value": 24900},
    {"tool_call_id": "compare", "path": "items.2.price_minor", "value": 24900},
])
async def test_invalid_or_null_fact_is_not_accepted_as_scalar_evidence(
    bad_claim: dict[str, object],
) -> None:
    result, block, provider, tool = await compare_run(answer(facts=[bad_claim]), answer())
    assert result.answer == TEXT and not block.data.issues
    assert len(provider.requests) == 3 and len(tool.calls) == 1


@pytest.mark.asyncio
async def test_nonempty_recommendations_cannot_widen_a_comparison() -> None:
    extra = [{"product_id": str(IDS[2]), "reason": "建议额外购买。",
              "fact_refs": [{"tool_call_id": "compare", "path": "items.0.name"}]}]
    result, block, provider, _ = await compare_run(answer(recommendations=extra), answer())
    assert result.answer == TEXT and not block.data.recommendations
    assert len(provider.requests) == 3


@pytest.mark.asyncio
async def test_repeated_invalid_comparison_keeps_safe_facts_and_discloses_limit() -> None:
    unsafe = "轻行头戴耳机完全静音，旅途头戴耳机已经为你付款。"
    result, block, provider, tool = await compare_run(answer(unsafe), answer(unsafe))
    assert unsafe not in result.answer and "完全静音" not in result.answer
    assert "249.00" in result.answer and "349.00" in result.answer
    assert "比较" in result.answer and block.data.issues
    assert len(provider.requests) == 3 and len(tool.calls) == 1
    assert block.data.answer_origin == "fallback"


@pytest.mark.asyncio
async def test_legacy_comparison_still_uses_the_existing_renderer() -> None:
    result, block, provider, _ = await compare_run(answer(), enabled=False)
    assert result.answer != TEXT and "已核对差异" in result.answer
    assert len(provider.requests) == 2 and not block.data.recommendations


@pytest.mark.asyncio
async def test_explicit_abstention_uses_safe_facts_without_an_unnecessary_model_call() -> None:
    result, block, provider, tool = await compare_run(answer(
        "现有资料不足以说明使用取舍。", outcome="unknown", facts=[],
    ))
    assert "尚不能完整说明取舍" in result.answer
    assert block.data.answer_origin == "fallback" and len(provider.requests) == 2
    assert len(tool.calls) == 1


def observed(rows: list[dict[str, JsonValue]], call_id: str = "compare") -> ToolSuccess:
    return ToolSuccess(tool_call_id=call_id, tool_name="compare_products",
                       output=to_json_object({"items": rows, "has_more": False}))


def test_current_user_budget_can_be_explained_without_becoming_a_product_price() -> None:
    text = "你的预算上限为400元。" + TEXT
    actual, block = verify_shopping_comparison(
        answer(text).content, (observed(products()),),
        constraints={"currency": "CNY", "max_price_minor": 40000},
    )
    assert actual == text and not block.data.issues


@pytest.mark.parametrize("change", ["same_name", "unsourced", "one_product", "mixed_currency"])
def test_unresolved_comparison_evidence_does_not_certify_prose(change: str) -> None:
    rows = products()
    text = TEXT
    if change == "same_name":
        rows[1]["name"] = rows[0]["name"]
    elif change == "unsourced":
        rows[0]["specifications"] = {"weight_g": 210, "battery_hours": 32,
                                     "noise_cancelling": False}
    elif change == "one_product":
        rows.pop()
    else:
        rows[1]["currency"] = "USD"
        text = "轻行头戴耳机更便宜。" + TEXT
    _, block = verify_shopping_comparison(answer(text).content, (observed(rows),), constraints={})
    assert block.data.issues and block.data.answer_origin == "fallback"


def test_a_current_null_specification_does_not_support_a_false_boolean() -> None:
    rows = products()
    rows[0]["specifications"] = {"source": "synthetic demo specifications",
                                 "weight_g": 210, "battery_hours": 32,
                                 "noise_cancelling": None}
    _, block = verify_shopping_comparison(answer().content, (observed(rows),), constraints={})
    assert block.data.issues


def test_older_price_cannot_be_verified_after_a_newer_comparison() -> None:
    rows = products()
    rows[0]["price_minor"] = 19900
    old = answer().content.replace('"compare"', '"old"')
    text, block = verify_shopping_comparison(
        old, (observed(products(), "old"), observed(rows)), constraints={},
    )
    assert text != TEXT and block.data.issues
    assert any("Unsupported fact" in issue for issue in block.data.issues)


@pytest.mark.parametrize("suffix", ["全网最轻", "全球最便宜", "续航最长且完全隔绝噪音"])
def test_current_pool_facts_cannot_certify_global_or_performance_claims(suffix: str) -> None:
    _, block = verify_shopping_comparison(
        answer(TEXT + NAMES[0] + suffix + "。").content,
        (observed(products()),), constraints={},
    )
    assert block.data.issues


def test_long_valid_comparison_keeps_full_body_with_bounded_persistent_summary() -> None:
    text = TEXT + "佩戴舒适度的具体测试资料尚未提供。" * 70
    actual, block = verify_shopping_comparison(
        answer(text).content, (observed(products()),), constraints={},
    )
    assert len(text) > 1000 and actual == text
    assert block.data.summary == text[:1000] and not block.data.issues


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", [
    "以下是两款耳机在价格、重量、续航和降噪方面的比较。",
    "两款都有现货，库存各8件。",
    "两款的佩戴方式均为头戴式。",
    "轻行头戴耳机不是入耳式。",
    "两款的防水等级未知，不能据此保证防水。",
    "两款检测报告和认证资料尚未提供。",
])
async def test_neutral_headings_and_true_stock_style_do_not_consume_repair(prefix: str) -> None:
    text = prefix + TEXT
    result, block, provider, _ = await compare_run(answer(text))
    assert result.answer == text and not block.data.issues and len(provider.requests) == 2


def test_newer_detail_also_invalidates_old_comparison_facts() -> None:
    newer = dict(products()[0], price_minor=19900)
    detail = ToolSuccess(tool_call_id="detail", tool_name="get_product_detail",
                         output=to_json_object(newer))
    actual, block = verify_shopping_comparison(
        answer().content, (observed(products()), detail), constraints={},
    )
    assert actual != TEXT and block.data.issues
    assert "249.00" not in actual and "199.00" in actual
    assert not any(f.subject == NAMES[0] and f.value == 24900 for f in block.data.facts)


def test_name_only_citations_cannot_mask_stale_prices_in_comparison_prose() -> None:
    detail = ToolSuccess(tool_call_id="detail", tool_name="get_product_detail",
        output=to_json_object(dict(products()[0], price_minor=19900)))
    names = [{"tool_call_id": "compare", "path": f"items.{i}.name", "value": name}
             for i, name in enumerate(NAMES)]
    actual, block = verify_shopping_comparison(
        answer(facts=names).content, (observed(products()), detail), constraints={},
    )
    assert actual != TEXT and block.data.outcome == "unknown" and block.data.issues
    assert "249.00" not in actual and "199.00" in actual


@pytest.mark.parametrize("message,positions", [
    ("比较第一款和第二款", (0, 1)),
    ("比较第三款和第一款", (2, 0)),
    ("比较首位和末位", (0, 2)),
])
def test_v2_comparison_ordinals_bind_the_trusted_display_order(
    message: str, positions: tuple[int, ...],
) -> None:
    decision = InteractionDecision(message, "shopping",
        SessionReferences(candidate_product_ids=IDS[:3]), read_product_ordinals=True)
    request = ToolCallRequest(tool_call_id="compare", name="compare_products",
        arguments=to_json_object({"product_ids": [str(IDS[1]), str(IDS[2])]}))
    actual = decision.prepare(request)
    assert actual.arguments["product_ids"] == tuple(str(IDS[i]) for i in positions)


@pytest.mark.asyncio
async def test_wrong_model_pair_is_rebound_before_the_reader_executes() -> None:
    result, block, provider, tool = await compare_run(
        answer(), requested_ids=(IDS[0], IDS[2]), candidates=IDS[:3],
    )
    assert tool.calls[0][1]["product_ids"] == tuple(str(id_) for id_ in IDS[:2])
    assert result.answer == TEXT and not block.data.issues and len(provider.requests) == 2


@pytest.mark.asyncio
async def test_reader_cannot_return_a_different_pair_than_the_executed_request() -> None:
    rows = products()
    rows[1].update(product_id=str(IDS[2]), name="云杉头戴耳机")
    wrong = ModelAnswer(content=answer().content.replace(NAMES[1], "云杉头戴耳机"))
    result, block, _, _ = await compare_run(wrong, wrong, rows=rows, candidates=IDS[:3])
    assert "云杉头戴耳机" not in result.answer and block.data.outcome == "unknown"
    assert result.presentation is not None
    assert not any(isinstance(b, ProductComparisonBlock) for b in result.presentation.blocks)
