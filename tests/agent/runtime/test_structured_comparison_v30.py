# ruff: noqa: RUF001
"""Structured comparisons keep model reasons and bind numeric/unknown statements."""

import copy
import json
import subprocess
import sys
from typing import Any, cast

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_comparison_answers_v23 import NAMES, answer, compare_run, products
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS


def payload() -> dict[str, Any]:
    root = cast(dict[str, Any], json.loads(answer().content))
    root["content"] = "比较说明"
    for i in range(2):
        root["facts"].append(
            {
                "tool_call_id": "compare",
                "path": f"items.{i}.specifications.use_cases.0",
                "value": "office",
            }
        )
    root["comparison"] = {
        "groups": [
            {
                "tool_call_id": "compare",
                "items": [
                    {
                        "product_id": str(IDS[0]),
                        "reason": "公开用途包含办公，可作为办公听音的候选；不支持降噪。",
                        "fact_refs": [
                            {
                                "tool_call_id": "compare",
                                "path": "items.0.specifications.use_cases.0",
                            },
                            {
                                "tool_call_id": "compare",
                                "path": "items.0.specifications.noise_cancelling",
                            },
                        ],
                        "preferences": [
                            {"kind": "lower_price", "against_product_id": str(IDS[1])},
                            {"kind": "lighter_weight", "against_product_id": str(IDS[1])},
                        ],
                    },
                    {
                        "product_id": str(IDS[1]),
                        "reason": "公开用途包含办公，公开规格标注支持降噪。",
                        "fact_refs": [
                            {
                                "tool_call_id": "compare",
                                "path": "items.1.specifications.use_cases.0",
                            },
                            {
                                "tool_call_id": "compare",
                                "path": "items.1.specifications.noise_cancelling",
                            },
                        ],
                        "preferences": [
                            {"kind": "longer_battery", "against_product_id": str(IDS[0])},
                            {"kind": "noise_cancelling"},
                        ],
                    },
                ],
                "differences": [
                    {
                        "field": field,
                        "left_product_id": str(IDS[1]),
                        "right_product_id": str(IDS[0]),
                    }
                    for field in ("price_minor", "weight_g", "battery_hours")
                ],
                "unknowns": [
                    {"field": field, "product_ids": [str(i) for i in IDS[:2]]}
                    for field in ("microphone_performance", "comfort_measurements")
                ],
            }
        ]
    }
    return root


def verify(
    root: dict[str, Any], rows: list[dict[str, Any]] | None = None
) -> tuple[str, TaskOutcomeBlock]:
    request = ToolCallRequest(
        tool_call_id="compare",
        name="compare_products",
        arguments=to_json_object({"product_ids": [str(i) for i in IDS[:2]]}),
    )
    observation = ToolSuccess(
        tool_call_id="compare",
        tool_name="compare_products",
        output=to_json_object(
            {"items": rows if rows is not None else products(), "has_more": False}
        ),
    )
    return verify_shopping_comparison(
        json.dumps(root, ensure_ascii=False),
        (observation,),
        requests=(request,),
        constraints={"currency": "CNY", "max_price_minor": 40000},
    )


def test_preserves_exact_model_reasons_and_derives_current_pair_values() -> None:
    root = payload()
    text, block = verify(root)
    assert block.data.answer_origin == "grounded" and not block.data.issues
    assert root["content"] in text
    assert block.data.summary == root['content']
    assert all(i["reason"] in text for i in root["comparison"]["groups"][0]["items"])
    assert all(word in text for word in ("100.00", "55", "16", "麦克风", "舒适度", "预算"))
    assert text.index(NAMES[0]) < text.index(NAMES[1])
    details = getattr(block.data, "comparison_details", None)
    assert details is not None and details.groups[0].tool_call_id == "compare"
    assert len(block.data.facts) <= 40
    TaskOutcomeBlock.model_validate_json(block.model_dump_json())


@pytest.mark.parametrize(
    "mutation",
    [
        "wrong_order",
        "missing_item",
        "third_item",
        "wrong_ref",
        "uncited_ref",
        "false_noise",
        "wrong_price",
        "wrong_weight",
        "wrong_battery",
        "third_against",
        "missing_against",
        "same_against",
        "third_difference",
        "self_difference",
        "model_amount",
        "known_absence",
        "false_absence",
        "third_unknown",
        "missing_group",
        "null_answer",
        "empty_object",
        "unsupported_reason",
        "blank_reason",
        "third_reason",
        "unsupported_intro",
    ],
)
def test_rejects_unverified_scopes_values_and_claims(mutation: str) -> None:
    root = payload()
    group = root["comparison"]["groups"][0]
    first, second = group["items"]
    if mutation == "wrong_order":
        group["items"].reverse()
    elif mutation == "missing_item":
        group["items"].pop()
    elif mutation == "third_item":
        second["product_id"] = str(IDS[2])
    elif mutation == "wrong_ref":
        first["fact_refs"] = second["fact_refs"]
    elif mutation == "uncited_ref":
        first["fact_refs"] = [{"tool_call_id": "compare", "path": "items.0.description"}]
    elif mutation == "false_noise":
        first["preferences"] = [{"kind": "noise_cancelling"}]
    elif mutation in {"wrong_price", "wrong_weight", "wrong_battery"}:
        target = first if mutation == "wrong_battery" else second
        kind = {
            "wrong_price": "lower_price",
            "wrong_weight": "lighter_weight",
            "wrong_battery": "longer_battery",
        }[mutation]
        target["preferences"] = [
            {"kind": kind, "against_product_id": str(IDS[1] if target is first else IDS[0])}
        ]
    elif mutation == "third_against":
        first["preferences"][0]["against_product_id"] = str(IDS[2])
    elif mutation == "missing_against":
        first["preferences"][0].pop("against_product_id")
    elif mutation == "same_against":
        first["preferences"][0]["against_product_id"] = str(IDS[0])
    elif mutation == "third_difference":
        group["differences"][0]["right_product_id"] = str(IDS[2])
    elif mutation == "self_difference":
        group["differences"][0]["right_product_id"] = str(IDS[1])
    elif mutation == "model_amount":
        group["differences"][0]["amount"] = 100
    elif mutation in {"known_absence", "false_absence"}:
        group["unknowns"] = [
            {
                "field": "weight_g" if mutation == "known_absence" else "noise_cancelling",
                "product_ids": [str(IDS[0])],
            }
        ]
    elif mutation == "third_unknown":
        group["unknowns"][0]["product_ids"] = [str(IDS[2])]
    elif mutation == "missing_group":
        group["tool_call_id"] = "unexecuted"
    elif mutation == "null_answer":
        root["comparison"] = None
    elif mutation == "empty_object":
        root["comparison"] = {}
    elif mutation == "blank_reason":
        first["reason"] = "   "
    elif mutation == "unsupported_reason":
        first["reason"] += "可以保证通话清晰。"
    elif mutation == "third_reason":
        first["reason"] += "星河头戴耳机有现货。"
    elif mutation == "unsupported_intro":
        root["content"] = "两款已经通过护眼认证。"
    _, block = verify(root)
    assert block.data.answer_origin == "fallback" and block.data.issues
    assert getattr(block.data, "comparison_details", None) is None


@pytest.mark.asyncio
async def test_runtime_uses_schema_and_keeps_cards() -> None:
    result, block, provider, tool = await compare_run(
        ModelAnswer(content=json.dumps(payload(), ensure_ascii=False))
    )
    assert not block.data.issues and getattr(block.data, "comparison_details", None) is not None
    assert len(provider.requests) == 2 and len(tool.calls) == 1
    schema = provider.requests[-1].output_schema
    assert schema is not None
    required = schema.get("required")
    assert isinstance(required, (list, tuple)) and "comparison" in required
    assert "100.00" in result.answer


@pytest.mark.asyncio
async def test_invalid_structure_uses_only_one_shared_repair() -> None:
    good = payload()
    bad = copy.deepcopy(good)
    bad["comparison"]["groups"][0]["items"][0]["preferences"] = [{"kind": "noise_cancelling"}]
    result, block, provider, tool = await compare_run(
        ModelAnswer(content=json.dumps(bad, ensure_ascii=False)),
        ModelAnswer(content=json.dumps(good, ensure_ascii=False)),
    )
    assert not block.data.issues and getattr(block.data, "comparison_details", None) is not None
    assert "100.00" in result.answer and len(provider.requests) == 3 and len(tool.calls) == 1
    assert not provider.requests[-1].tools


@pytest.mark.parametrize(
    "description,missing",
    [
        ("支持蓝牙功能，蓝牙版本尚未提供。", True),
        ("支持蓝牙5.3，佩戴舒适度未知。", False),
        ("支持蓝牙5.3 佩戴舒适度未知。", False),
        ("不支持蓝牙功能。", False),
    ],
)
def test_version_absence_is_property_specific(description: str, missing: bool) -> None:
    root = payload()
    root["comparison"]["groups"][0]["unknowns"] = [
        {"field": "bluetooth_version", "product_ids": [str(IDS[0])]}
    ]
    rows = copy.deepcopy(products())
    rows[0]["description"] = description
    _, block = verify(root, rows)
    assert (getattr(block.data, "comparison_details", None) is not None) is missing


def test_truncated_card_group_cannot_retain_complete_structured_explanation() -> None:
    from ecommerce_agent.agent.models.comparisons import ComparisonExplanation
    from ecommerce_agent.presentation.bounds import merge_task_presentation
    from ecommerce_agent.presentation.models import Presentation, ProductComparisonBlock
    from ecommerce_agent.presentation.task_models import TaskOutcome

    details = ComparisonExplanation.model_validate(payload()["comparison"])
    original = Presentation(
        blocks=(
            ProductComparisonBlock.model_validate(
                {
                    "kind": "product_comparison",
                    "data": {
                        "items": products(),
                        "has_more": False,
                        "observed_at": "2026-10-16T01:00:00Z",
                    },
                }
            ),
        ),
        truncated=True,
    )
    task = TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping", intent="compare", outcome="verified", comparison_details=details
        )
    )
    result = merge_task_presentation(original, task)
    final = next(b for b in result.blocks if isinstance(b, TaskOutcomeBlock))
    assert final.data.outcome == "unknown" and final.data.comparison_details is None
    assert not any(isinstance(b, ProductComparisonBlock) for b in result.blocks)


def test_oversized_structured_task_has_a_terminating_atomic_fallback() -> None:
    code = """
from uuid import UUID
from ecommerce_agent.agent.models.comparisons import ComparisonExplanation
from ecommerce_agent.presentation.bounds import _bounded_task
from ecommerce_agent.presentation.task_models import TaskOutcome,TaskOutcomeBlock
groups=[]
for g in range(2):
    groups.append({'tool_call_id':str(g),'items':[{'product_id':str(UUID(int=g*10+i+1)),
        'reason':'界'*800,'fact_refs':[{'tool_call_id':str(g),'path':f'items.{i}.name'}]}
        for i in range(10)]})
data=TaskOutcome(task_mode='shopping',intent='compare',outcome='verified',
    comparison_details=ComparisonExplanation.model_validate({'groups':groups}))
block,changed=_bounded_task(TaskOutcomeBlock(data=data))
assert changed and block.data.comparison_details is None and block.data.outcome=='unknown'
print('atomic bounded fallback')
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=4,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("Structured details keep the task-bound loop running without reducing it")
    assert result.returncode == 0, result.stderr


def grouped_case(
    *, changed: bool = False, cross_pair: bool = False, incomplete: bool = False
) -> tuple[str, TaskOutcomeBlock]:
    rows = copy.deepcopy(products())
    later_a, third = copy.deepcopy(rows[0]), copy.deepcopy(rows[1])
    third.update(product_id=str(IDS[2]), name="第三款演示耳机", sku="EAR-3", price_minor=39900)
    if changed:
        later_a["price_minor"] = 29900
    root: dict[str, Any] = {
        "outcome": "answer",
        "content": "比较说明",
        "facts": [],
        "comparison": {"groups": []},
    }
    requests, observations = [], []
    for call, group_rows in [("first", rows), ("second", [later_a, third])]:
        ids = [str(p["product_id"]) for p in group_rows]
        requests.append(
            ToolCallRequest(
                tool_call_id=call,
                name="compare_products",
                arguments=to_json_object({"product_ids": ids}),
            )
        )
        observations.append(
            ToolSuccess(
                tool_call_id=call,
                tool_name="compare_products",
                output=to_json_object({"items": group_rows, "has_more": False}),
            )
        )
        items = []
        for i, p in enumerate(group_rows):
            root["facts"].append(
                {"tool_call_id": call, "path": f"items.{i}.name", "value": p["name"]}
            )
            items.append(
                {
                    "product_id": p["product_id"],
                    "reason": "公开用途包含办公，可作为办公听音的候选。",
                    "fact_refs": [{"tool_call_id": call, "path": f"items.{i}.name"}],
                }
            )
        root["comparison"]["groups"].append(
            {
                "tool_call_id": call,
                "items": items,
                "differences": [
                    {"field": "price_minor", "left_product_id": ids[1], "right_product_id": ids[0]}
                ],
            }
        )
    if cross_pair:
        root["comparison"]["groups"][0]["differences"][0]["right_product_id"] = str(IDS[2])
    if incomplete:
        root["comparison"]["groups"].pop()
        observations.pop()
        root["facts"] = [c for c in root["facts"] if c["tool_call_id"] == "first"]
    return verify_shopping_comparison(
        json.dumps(root, ensure_ascii=False),
        tuple(observations),
        requests=tuple(requests),
        constraints={},
    )


def test_overlapping_completed_groups_preserve_order_and_separate_snapshots() -> None:
    text, block = grouped_case()
    assert not block.data.issues and block.data.comparison_details is not None
    assert [g.tool_call_id for g in block.data.comparison_details.groups] == ["first", "second"]
    assert "100.00" in text and "150.00" in text and "第2组" in text


@pytest.mark.parametrize("change", ["changed", "cross_pair", "incomplete"])
def test_overlapping_groups_do_not_borrow_new_values_or_other_group_members(change: str) -> None:
    _, block = grouped_case(
        changed=change == "changed",
        cross_pair=change == "cross_pair",
        incomplete=change == "incomplete",
    )
    assert block.data.issues and block.data.comparison_details is None
    if change == "changed":
        assert block.data.outcome == "unknown"


def test_earlier_unrelated_products_do_not_starve_required_comparison_evidence() -> None:
    root = payload()
    request = ToolCallRequest(
        tool_call_id="compare",
        name="compare_products",
        arguments=to_json_object({"product_ids": [str(i) for i in IDS[:2]]}),
    )
    earlier = []
    from uuid import UUID

    for i in range(10):
        product = copy.deepcopy(products()[0])
        product.update(product_id=str(UUID(int=100 + i)), name=f"此前样品{i}", sku=f"OLD-{i}")
        earlier.append(
            ToolSuccess(
                tool_call_id=f"old-{i}",
                tool_name="get_product_detail",
                output=to_json_object(product),
            )
        )
    current = ToolSuccess(
        tool_call_id="compare",
        tool_name="compare_products",
        output=to_json_object({"items": products(), "has_more": False}),
    )
    _, block = verify_shopping_comparison(
        json.dumps(root, ensure_ascii=False),
        (*earlier, current),
        requests=(request,),
        constraints={},
    )
    assert not block.data.issues and block.data.comparison_details is not None
    assert all(f.tool_call_id == "compare" for f in block.data.facts)
    assert len(block.data.facts) <= 40


def test_required_reference_values_must_fit_the_existing_client_scalar_limit() -> None:
    root = payload()
    rows = copy.deepcopy(products())
    description = "Office use. " + "x" * 1090
    rows[0]["description"] = description
    root["facts"].append(
        {"tool_call_id": "compare", "path": "items.0.description", "value": description}
    )
    root["comparison"]["groups"][0]["items"][0].update(
        reason="公开介绍描述办公用途。",
        fact_refs=[{"tool_call_id": "compare", "path": "items.0.description"}],
    )
    _, block = verify(root, rows)
    assert block.data.comparison_details is None and block.data.issues


def test_required_fact_union_over_forty_is_rejected_without_silently_dropping_refs() -> None:
    from uuid import UUID

    root: dict[str, Any] = {
        "outcome": "answer",
        "content": "比较说明",
        "facts": [],
        "comparison": {"groups": [{"tool_call_id": "compare", "items": []}]},
    }
    rows = []
    for i in range(8):
        product = cast(dict[str, Any], copy.deepcopy(products()[0]))
        product.update(
            product_id=str(UUID(int=300 + i)),
            name=f"样品耳机{i}",
            sku=f"EIGHT-{i}",
            price_minor=10000 + i * 1000,
        )
        rows.append(product)
        refs = []
        for field in ("name", "price_minor", "weight_g", "battery_hours", "noise_cancelling"):
            path = (
                f"items.{i}."
                + (
                    "specifications."
                    if field in {"weight_g", "battery_hours", "noise_cancelling"}
                    else ""
                )
                + field
            )
            value = (
                product["specifications"][field]
                if field in {"weight_g", "battery_hours", "noise_cancelling"}
                else product[field]
            )
            root["facts"].append({"tool_call_id": "compare", "path": path, "value": value})
            refs.append({"tool_call_id": "compare", "path": path})
        root["comparison"]["groups"][0]["items"].append(
            {
                "product_id": product["product_id"],
                "reason": "公开用途包含办公，可作为办公听音候选。",
                "fact_refs": refs,
            }
        )
    root["comparison"]["groups"][0]["items"][0]["preferences"] = [
        {"kind": "lower_price", "against_product_id": rows[1]["product_id"]}
    ]
    request = ToolCallRequest(
        tool_call_id="compare",
        name="compare_products",
        arguments=to_json_object({"product_ids": [p["product_id"] for p in rows]}),
    )
    observation = ToolSuccess(
        tool_call_id="compare",
        tool_name="compare_products",
        output=to_json_object({"items": rows, "has_more": False}),
    )
    _, block = verify_shopping_comparison(
        json.dumps(root, ensure_ascii=False), (observation,), requests=(request,), constraints={}
    )
    assert block.data.comparison_details is None and any("展示上限" in i for i in block.data.issues)


def test_derived_scalar_evidence_cannot_exceed_client_safe_integer_range() -> None:
    root = payload()
    rows = copy.deepcopy(products())
    rows[0]["price_minor"] = 2**53 + 1
    root["facts"] = [
        {"tool_call_id": "compare", "path": f"items.{i}.name", "value": p["name"]}
        for i, p in enumerate(rows)
    ]
    for i, item in enumerate(root["comparison"]["groups"][0]["items"]):
        item["preferences"] = []
        item["fact_refs"] = [{"tool_call_id": "compare", "path": f"items.{i}.name"}]
    _, block = verify(root, rows)
    assert block.data.comparison_details is None and block.data.issues


@pytest.mark.parametrize(
    ("currency", "expected"),
    [
        ("CNY", "100.00元"),
        ("USD", "USD 100.00"),
        ("JPY", "JPY 10000"),
        ("KWD", "KWD 10.000"),
        ("ZZZ", "10000（最小货币单位，币种或换算规则待确认）"),
    ],
)
def test_price_difference_uses_actual_currency_minor_units(currency: str, expected: str) -> None:
    rows = cast(list[dict[str, Any]], copy.deepcopy(products()))
    root = payload()
    for row in rows:
        row["currency"] = currency
    for fact in root["facts"]:
        if fact["path"].endswith(".currency"):
            fact["value"] = currency
    for item in root["comparison"]["groups"][0]["items"]:
        item["preferences"] = []
    request = ToolCallRequest(
        tool_call_id="compare", name="compare_products",
        arguments=to_json_object({"product_ids": [row["product_id"] for row in rows]}),
    )
    observation = ToolSuccess(
        tool_call_id="compare", tool_name="compare_products",
        output=to_json_object({"items": rows, "has_more": False}),
    )
    text, block = verify_shopping_comparison(
        json.dumps(root, ensure_ascii=False), (observation,), requests=(request,), constraints={}
    )
    assert block.data.comparison_details is not None and not block.data.issues
    assert expected in text


@pytest.mark.parametrize(
    ("field", "public", "missing"),
    [
        ("use_cases", "公开介绍：适合办公。", False),
        ("use_cases", "面向通勤场景。", False),
        ("use_cases", "未说明适合办公。", True),
        ("use_cases", "是否适合办公未知。", True),
        ("use_cases", "不适合办公。", True),
        ("noise_cancelling", "主动降噪头戴耳机", False),
        ("noise_cancelling", "不支持主动降噪。", False),
        ("noise_cancelling", "是否支持主动降噪未知。", True),
        ("noise_cancelling", "未提供主动降噪资料。", True),
        ("noise_performance_measurements", "主动降噪头戴耳机", True),
    ],
)
def test_public_field_absence_respects_evidence_and_uncertainty(
    field: Any, public: str, missing: bool,
) -> None:
    from ecommerce_agent.agent.runtime.structured_comparisons import _missing

    product = cast(dict[str, Any], copy.deepcopy(products()[0]))
    product["specifications"]["use_cases"] = []
    product["specifications"]["noise_cancelling"] = None
    product["name"] = "演示耳机"
    product["description"] = public
    assert _missing(product, field) is missing


@pytest.mark.parametrize("outside_ordinal", [False, True])
def test_own_exact_name_does_not_become_an_ordinal_reference(outside_ordinal: bool) -> None:
    rows = cast(list[dict[str, Any]], copy.deepcopy(products()))
    root = payload()
    rows[0]["name"] = "第三款演示耳机"
    root["facts"][0]["value"] = rows[0]["name"]
    item = root["comparison"]["groups"][0]["items"][0]
    item["reason"] = "第三款演示耳机公开用途包含办公，可作为办公听音的候选。"
    if outside_ordinal:
        item["reason"] += "第二款也适合办公。"
    text, block = verify(root, rows)
    assert (block.data.comparison_details is not None) is not outside_ordinal
    if not outside_ordinal:
        assert item["reason"] in text
