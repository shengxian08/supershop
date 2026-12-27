"""No-network contracts for the isolated OpenJudge adapter."""
# ruff: noqa: RUF001

import asyncio
import json
import sys
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
judge = import_module("quality_openjudge")


class Grader:
    def __init__(self, score: int = 5) -> None:
        self.inputs: list[dict[str, Any]] = []
        self.score = score

    async def aevaluate(self, **kwargs: Any) -> Any:
        self.inputs.append(kwargs)
        return SimpleNamespace(score=self.score, reason="Contact private@example.com")


def recorded_turn() -> dict[str, Any]:
    name = "青岚降噪耳机（合成商品）"
    product = {
        "product_id": "e3000000-0000-4000-8000-000000000001",
        "sku": "QL-ANC-01",
        "name": name,
        "price_minor": 29_900,
        "currency": "CNY",
        "specifications": {"weight_g": 260, "source": "synthetic demo specifications"},
    }
    return {
        "case_id": "blind-01",
        "turn": 1,
        "submitted_body": {"message": "帮我选耳机", "task_mode": "shopping"},
        "run": {"run_id": "private-run", "tool_call_count": 1},
        "result": {"run_id": "private-run", "status": "success", "answer": f"{name}重260克"},
        "products": {product["product_id"]: {**product, "internal_note": "private@example.com"}},
        "steps": {
            "complete": True,
            "items": [
                {
                    "kind": "tool",
                    "sequence": 2,
                    "status": "succeeded",
                    "tool_name": "search_products_filtered",
                    "display": {
                        "input": [{"key": "query", "value": "private@example.com"}],
                        "presentation": {
                            "blocks": [{"kind": "product_search", "data": {"items": [product]}}],
                        },
                    },
                },
            ],
        },
    }


def test_projection_only_exports_matching_public_facts_and_tool_status() -> None:
    evidence = judge.project_turn(recorded_turn(), ["帮我选耳机"], judge.TOOL_DESCRIPTIONS)
    report = evidence.portable()
    assert report["facts"][0]["value"] == 29_900
    assert [fact["field"] for fact in report["facts"]] == ["price_minor", "weight_g"]
    assert report["tool_steps"] == [
        {"evidence_id": "tool-2", "name": "search_products_filtered", "status": "succeeded"},
    ]
    exported = json.dumps(report)
    assert not any(value in exported for value in ("private", "product_id", "answer", "message"))


def test_unverified_or_incomplete_steps_do_not_produce_grades() -> None:
    raw = recorded_turn()
    raw["steps"]["complete"] = False
    evidence = judge.project_turn(raw, ["帮我选耳机"], judge.TOOL_DESCRIPTIONS)
    grader = Grader()
    scored = asyncio.run(judge.score_turn(evidence, grader, grader, timeout=1))
    assert scored["groundedness"]["status"] == "unobservable"
    assert scored["tool_selection"]["status"] == "unobservable"
    assert not grader.inputs


def test_grader_receives_no_raw_tool_arguments_and_errors_stay_unknown() -> None:
    evidence = judge.project_turn(recorded_turn(), ["帮我选耳机"], judge.TOOL_DESCRIPTIONS)
    ground, tools = Grader(), Grader(0)
    scored = asyncio.run(judge.score_turn(evidence, ground, tools, timeout=1))
    assert scored["groundedness"]["score"] == 5
    assert scored["groundedness"]["evidence_ids"] == ["fact-1", "fact-2"]
    assert "private@example.com" not in scored["groundedness"]["reason"]
    assert "260" in ground.inputs[0]["context"]
    assert "private" not in json.dumps(tools.inputs)
    assert tools.inputs[0]["tool_calls"][0]["arguments"] == {}
    assert scored["tool_selection"]["status"] == "unobservable"


def test_conflicting_facts_and_sensitive_answer_fail_closed() -> None:
    raw = recorded_turn()
    next(iter(raw["products"].values()))["price_minor"] = 19_900
    raw["result"]["answer"] = "客户邮箱 private@example.com"
    evidence = judge.project_turn(raw, ["帮我选耳机"], judge.TOOL_DESCRIPTIONS)
    assert evidence.answer is None
    assert [fact["field"] for fact in evidence.portable()["facts"]] == ["weight_g"]


def test_rejects_unverified_profile_and_modified_frozen_prompt(tmp_path: Path) -> None:
    dataset = tmp_path / "acceptance.json"
    dataset.write_text(
        json.dumps(
            {
                "cases": [{"id": "blind-01", "turns": [{"message": "帮我选耳机"}]}],
            }
        ),
        encoding="utf-8",
    )
    path = tmp_path / "summary.json"
    summary: dict[str, Any] = {
        "dataset": "acceptance",
        "dataset_sha256": sha256(dataset.read_bytes()).hexdigest(),
        "source_sha256": "a" * 64,
        "harness_sha256": "b" * 64,
        "source_unchanged": True,
        "dataset_unchanged": True,
        "harness_unchanged": True,
        "model": {"data": "synthetic", "external_calls": "openai-api"},
        "quality_profile": True,
        "quality_strategy": "A",
        "quality_profile_metadata": {
            "quality_profile": True,
            "quality_strategy": "A",
            "checkout_payment_mode": "synthetic_auto",
            "quality_shopping_tools": sorted(judge.TOOL_DESCRIPTIONS),
        },
        "cases": [{"case_id": "blind-01", "turns": 1}],
    }
    path.write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="isolated synthetic"):
        judge.load_run(tmp_path, dataset_root=tmp_path, max_turns=1)
    summary["quality_profile_metadata"]["checkout_payment_mode"] = "disabled"
    path.write_text(json.dumps(summary), encoding="utf-8")
    raw = recorded_turn()
    raw["submitted_body"]["message"] = "custom content"
    (tmp_path / "blind-01-01.json").write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="frozen prompt"):
        judge.load_run(tmp_path, dataset_root=tmp_path, max_turns=1)
