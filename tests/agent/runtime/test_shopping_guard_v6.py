# ruff: noqa: RUF001
"""Evidence-driven guards for natural predicates and public scalar list references."""

import json
from collections.abc import Mapping
from typing import cast

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.task_results import _read
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object, to_mutable_json_object
from tests.agent.runtime.test_shopping_dialogue_v2 import answer, observation


def _observed(noise: bool | None = None) -> ToolSuccess:
    observed = observation()
    assert isinstance(observed.output, Mapping)
    data = to_mutable_json_object(observed.output)
    items = data["items"]
    assert isinstance(items, list) and isinstance(items[3], dict)
    items[3]["specifications"] = {
        "source": "published",
        "use_cases": ["office"],
        "noise_cancelling": noise,
    }
    return observed.model_copy(update={"output": to_json_object(data)})


@pytest.mark.parametrize(
    ("summary", "valid"),
    [
        ("均在500元以内。", True),
        ("价格不超过399元。", True),
        ("价格至少300元。", True),
        ("售价低于400元。", True),
        ("售价高于399元。", False),
        ("售价低于399元。", False),
        ("均在300元以内。", False),
        ("售价至少400元。", False),
        ("售价500元。", False),
    ],
)
def test_money_predicate_is_checked_against_actual_price(summary: str, valid: bool) -> None:
    value = json.loads(answer())
    value["content"] = summary
    rendered, block = verify_shopping_answer(
        json.dumps(value), (observation(),), intent="recommend", constraints={}
    )
    assert block.data.outcome == "verified"
    assert (block.data.answer_origin == "grounded") is valid
    assert (summary in rendered) is valid
    assert bool(block.data.issues) is not valid


@pytest.mark.parametrize(("budget", "valid"), [(50000, True), (60000, False)])
def test_budget_statement_is_about_saved_constraint(budget: int, valid: bool) -> None:
    value = json.loads(answer())
    value["content"] = "你的预算为500元，这款可以考虑。"
    rendered, block = verify_shopping_answer(
        json.dumps(value),
        (observation(),),
        intent="recommend",
        constraints={"max_price_minor": budget, "currency": "CNY"},
    )
    assert block.data.outcome == "verified"
    assert (block.data.answer_origin == "grounded") is valid
    assert (value["content"] in rendered) is valid
    assert bool(block.data.issues) is not valid


@pytest.mark.parametrize(("excluded", "valid"), [(["耳机", "音箱"], True), (["耳机"], False)])
def test_excluded_subject_summary_requires_verified_constraints(
    excluded: list[str],
    valid: bool,
) -> None:
    value = json.loads(answer())
    value["content"] = "已按你的要求排除耳机和音箱。"
    rendered, block = verify_shopping_answer(
        json.dumps(value),
        (observation(),),
        intent="recommend",
        constraints={"exclude_terms": cast(JsonValue, excluded)},
    )
    assert block.data.outcome == "verified"
    assert (block.data.answer_origin == "grounded") is valid
    assert (value["content"] in rendered) is valid
    assert bool(block.data.issues) is not valid


def test_non_judgment_does_not_assert_missing_feature() -> None:
    text = "亮度调节等参数未提供，不做护眼判断。"
    _, block = verify_shopping_answer(
        answer(reason=text), (observation(),), intent="recommend", constraints={}
    )
    assert block.data.outcome == "verified"


@pytest.mark.parametrize("reason", ["降噪不支持。", "不支持降噪。", "降噪功能为否。"])
@pytest.mark.parametrize("noise", [True, False, None])
def test_negative_boolean_claim_has_correct_polarity(reason: str, noise: bool | None) -> None:
    _, block = verify_shopping_answer(
        answer(reason=reason), (_observed(noise),), intent="recommend", constraints={}
    )
    assert (block.data.outcome == "verified") is (noise is False)


def test_public_use_case_scalar_reference_is_accepted_and_retained() -> None:
    value = json.loads(answer())
    path = "items.3.specifications.use_cases.0"
    value["recommendations"][0]["fact_refs"] = [{"tool_call_id": "search", "path": path}]
    value["facts"] = [{"tool_call_id": "search", "path": path, "value": "office"}]
    _, block = verify_shopping_answer(
        json.dumps(value), (_observed(),), intent="recommend", constraints={}
    )
    assert block.data.outcome == "verified"
    assert any(f.path == path and f.value == "office" for f in block.data.facts)


@pytest.mark.parametrize(
    "path",
    [
        "items.3.specifications.use_cases",
        "items.3.secret.0",
        "items.3.specifications.use_cases.999",
        "items.3.specifications.use_cases.-1",
    ],
)
def test_bad_reference_reports_exact_path_without_raw_provider_content(path: str) -> None:
    value = json.loads(answer())
    value["facts"] = [{"tool_call_id": "search", "path": path, "value": ["office"]}]
    _, block = verify_shopping_answer(
        json.dumps(value), (_observed(),), intent="recommend", constraints={}
    )
    assert block.data.outcome == "unknown"
    assert any(path in issue for issue in block.data.issues)
    assert all(len(issue) <= 500 for issue in block.data.issues)
    assert not any('"recommendations"' in issue for issue in block.data.issues)


@pytest.mark.parametrize("values", [["secret"], [123], ["office"] * 50])
def test_use_case_reference_requires_bounded_typed_public_values(values: list[object]) -> None:
    with pytest.raises(ValueError):
        _read(
            {"specifications": {"source": "published", "use_cases": values}},
            "specifications.use_cases.0",
        )
