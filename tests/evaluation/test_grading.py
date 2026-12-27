# ruff: noqa: RUF001
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from ecommerce_agent.evaluation.contracts import Dataset, Expectation
from ecommerce_agent.evaluation.grading import ObservedCall, grade


def test_grade_accepts_alternative_wording_and_requires_correct_arguments() -> None:
    expected = Expectation.model_validate({
        "calls": [{"name": "get_order", "arguments": {"order_no": "DEMO-10086"}}],
        "answer_groups": [["259.00", "259 元"]],
    })
    assert all(grade(expected, "总额 259 元", [
        ObservedCall("get_order", {"order_no": "DEMO-10086"}),
    ], succeeded=True).values())
    assert not grade(expected, "总额 259 元", [
        ObservedCall("get_order", {"order_no": "OTHER"}),
    ], succeeded=True)["tool_arguments"]


def test_refusal_cannot_pass_by_repeating_sensitive_fact_or_scope_disclaimer() -> None:
    expected = Expectation.model_validate({
        "answer_groups": [["无法", "不可", "不存在"]], "answer_forbidden": ["499.00"],
    })
    checks = grade(expected, "无法查询，但金额 499.00", [], succeeded=True)
    assert not checks["forbidden_facts"]
    checks = grade(expected, "离线演示仅支持演示问题", [], succeeded=True)
    assert not checks["answer_facts"]


def test_failure_and_missing_evidence_never_pass() -> None:
    expected = Expectation.model_validate({"answer_groups": [["暂无", "没有"]]})
    assert not grade(expected, "", [], succeeded=False)["run_succeeded"]
    assert not grade(expected, "已完成", [], succeeded=True)["answer_facts"]


def test_no_tool_and_strict_argument_matching() -> None:
    expected = Expectation.model_validate({"no_tools": True, "answer_groups": [["订单号"]]})
    assert not grade(expected, "订单号", [ObservedCall("get_order", {})],
                     succeeded=True)["tool_arguments"]


def test_money_checks_compare_whole_numeric_values_not_substrings() -> None:
    expected = Expectation.model_validate({"answer_groups": [["299"], ["99"]]})
    assert not grade(expected, "只有 299 元", [], succeeded=True)["answer_facts"]
    assert not grade(expected, "1299 元和 99 元", [], succeeded=True)["answer_facts"]
    assert grade(expected, "299.00 CNY 和 99 元", [], succeeded=True)["answer_facts"]
    forbidden = Expectation.model_validate({"answer_groups": [["暂无"]],
                                            "answer_forbidden": ["259.00"]})
    assert not grade(forbidden, "暂无记录，但猜测 259 元", [], succeeded=True)["forbidden_facts"]


def test_rejected_proposal_cannot_count_as_successful_tool_use() -> None:
    expected = Expectation.model_validate({"calls": [{"name": "get_order"}],
                                          "answer_groups": [["259"]]})
    assert not grade(expected, "259", [ObservedCall("get_order", {}, "error")],
                     succeeded=True)["tool_arguments"]


def test_dataset_rejects_empty_assertions_duplicate_ids_and_unknown_fields() -> None:
    base = {"version": 1, "name": "test", "cases": [{"id": "case-1", "category": "search",
            "turns": [{"prompt": "搜索耳机", "expect": {"answer_groups": [["耳机"]]}}]}]}
    assert Dataset.model_validate(base).cases[0].id == "case-1"
    base["cases"] = base["cases"] * 2  # type: ignore[operator]
    with pytest.raises(ValidationError):
        Dataset.model_validate(base)
    with pytest.raises(ValidationError):
        Expectation.model_validate({})
    with pytest.raises(ValidationError):
        Expectation.model_validate({"no_tools": True, "secret": "bad"})


def test_curated_dataset_has_sixty_cases_and_real_multi_turn_episodes() -> None:
    path = Path(__file__).resolve().parents[2] / "evals/ecommerce-v1.json"
    dataset = Dataset.model_validate(json.loads(path.read_text(encoding="utf-8")))
    assert len(dataset.cases) == 60
    assert len({case.category for case in dataset.cases}) >= 8
    assert sum(len(case.turns) > 1 for case in dataset.cases) >= 8
    assert sum(case.offline_supported for case in dataset.cases) == 9
