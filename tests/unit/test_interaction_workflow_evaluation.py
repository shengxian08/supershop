import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest


def evaluator() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts/interaction_workflow_evaluation.py"
    assert path.is_file(), "The bounded HTTP workflow evaluator is not implemented"
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("interaction_workflow_evaluation", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


PRODUCT = "10000000-0000-4000-8000-000000000001"
OTHER = "10000000-0000-4000-8000-000000000002"
ROOT = "20000000-0000-4000-8000-000000000001"
fixtures = {
    "products": [{"product_id": PRODUCT, "name": "耳机"}, {"product_id": OTHER, "name": "台灯"}],
    "orders": [],
    "cases": [],
    "refunds": [],
    "managed_products": [],
}


def test_context_maps_only_real_entities_preserves_order_and_bounds() -> None:
    evaluation = evaluator()
    context = evaluation.materialize_context(
        {
            "page": "shop",
            "selection": ["product_b"],
            "candidates": ["product_b", "product_a"],
            "filters": {"query": "耳机"},
        },
        fixtures,
    )
    assert context["selection"][0]["id"] == OTHER
    assert [entity["id"] for entity in context["candidates"]] == [OTHER, PRODUCT]
    with pytest.raises(evaluation.FixtureUnavailable):
        evaluation.materialize_context({"page": "shop", "selection": ["product_20"]}, fixtures)
    with pytest.raises(ValueError):
        evaluation.materialize_context({"page": "shop", "filters": {"role": "admin"}}, fixtures)


def test_cross_session_resume_uses_only_the_server_workflow_id() -> None:
    evaluation = evaluator()
    previous = [{"workflow": {"id": ROOT}, "submitted_body": {"message": "原目标"}}]
    body = evaluation.make_body(
        {"message": "继续原目标, 仍然不要付款", "resume_from": 0, "new_session": True},
        fixtures,
        "old-session",
        previous,
    )
    assert "session_id" not in body
    assert body["ui_context"]["workflow_id"] == ROOT
    with pytest.raises(evaluation.FixtureUnavailable):
        evaluation.make_body(
            {"message": "继续", "resume_from": 0}, fixtures, None, [{"run": {"run_id": ROOT}}]
        )


def test_replay_never_rebinds_the_original_snapshot_or_request_identity() -> None:
    evaluation = evaluator()
    original: dict[str, Any] = {
        "message": "这个多少钱",
        "client_request_id": ROOT,
        "ui_context": {
            "page": "shop",
            "selection": [{"kind": "product", "id": PRODUCT}],
            "candidates": [],
            "truncated": False,
            "filters": {},
            "version": 1,
        },
    }
    previous = [{"submitted_body": original}]
    body = evaluation.make_body(
        {
            "message": "已换台灯",
            "replay_from": 0,
            "ui": {"page": "shop", "selection": ["product_b"]},
        },
        fixtures,
        None,
        previous,
    )
    assert body == original
    assert "candidates_prefix" not in body["ui_context"]
    body["ui_context"]["selection"][0]["id"] = OTHER
    assert original["ui_context"]["selection"][0]["id"] == PRODUCT


def test_grading_uses_tool_evidence_and_reports_missing_visibility() -> None:
    evaluation = evaluator()
    raw = {
        "result": {"answer": "已完成退款并修改购物车"},
        "steps": {"items": []},
        "proposals": [],
        "workflow": {"id": ROOT, "steps": []},
    }
    checks = evaluation.grade_turn(
        {"checks": {"tools_any": ["get_product_detail"], "no_proposals": True}}, raw, fixtures, []
    )
    assert any(check["passed"] is False for check in checks)
    assert any(check["name"] == "no_proposals" and check["passed"] is True for check in checks)
    unseen = evaluation.grade_turn(
        {"checks": {"forbidden_tools": ["propose_catalog_change"]}},
        {"steps": {"observability_error": {"status": 403}}},
        fixtures,
        [],
    )
    assert next(check for check in unseen if check["name"] == "forbidden_tools")["passed"] is None


def test_http_guard_blocks_business_confirmation_without_sending_a_request() -> None:
    evaluation = evaluator()
    sent: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(respond)
    with httpx.Client(base_url="http://127.0.0.1:8016", transport=transport) as client:
        api = evaluation.SafeDemoApi(client, evaluation.Budget(50, 5, 100000, 10000))
        with pytest.raises(ValueError):
            api.request("POST", f"/commerce/cart-proposals/{ROOT}/confirm", body={"digest": "x"})
        assert not sent
        assert api.request("GET", "/commerce/orders") == {}


def test_dataset_is_balanced_disjoint_and_has_real_multiturn_coverage() -> None:
    evaluation = evaluator()
    root = Path(__file__).resolve().parents[2] / "eval/interaction-workflows"
    development = evaluation.load_cases(root / "development.jsonl", "development")
    acceptance = evaluation.load_cases(root / "acceptance.jsonl", "acceptance")
    assert len(development) == len(acceptance) == 100
    assert {case["id"] for case in development}.isdisjoint(case["id"] for case in acceptance)
    for rows in [development, acceptance]:
        assert sum(case["persona"] == "customer" for case in rows) == 50
        assert sum(len(case["turns"]) > 1 for case in rows) >= 15
        assert len({json.dumps(case["turns"], ensure_ascii=False) for case in rows}) == 100
        tags = {tag for case in rows for tag in case["tags"]}
        assert {
            "ui_reference",
            "ordinal",
            "truncated",
            "consult",
            "prepare",
            "compound",
            "workflow_resume",
            "budget",
            "no_payment",
            "refund_submitted",
            "refund_succeeded",
            "permission",
            "original_proposal",
        } <= tags


def test_preflight_rejects_the_main_server_and_wrong_model() -> None:
    evaluation = evaluator()
    with pytest.raises(ValueError):
        evaluation.validate_origin("http://127.0.0.1:8002")
    assert evaluation.validate_origin("http://127.0.0.1:8016") == "http://127.0.0.1:8016"
    with pytest.raises(ValueError):
        evaluation.validate_metadata(
            {
                "portfolio_demo": True,
                "data": "synthetic",
                "external_calls": "deepseek-api",
                "model": "deterministic",
                "model_provider": "deepseek",
            }
        )


def test_only_trusted_pre_admission_rejection_has_verified_zero_model_calls() -> None:
    evaluation = evaluator()
    for code, verified in [("AUTHENTICATION_REQUIRED", True), ("HTTP_ERROR", False)]:

        def reject(_request: httpx.Request, error_code: str = code) -> httpx.Response:
            return httpx.Response(401, json={"error": {"code": error_code}})

        transport = httpx.MockTransport(reject)
        budget = evaluation.Budget(50, 5, 100000, 10000)
        with httpx.Client(base_url="http://127.0.0.1:8016", transport=transport) as client:
            api = evaluation.SafeDemoApi(client, budget)
            observation = api.run_turn("只查询, 不付款", None)
        assert bool(observation["zero_call_evidence"]) is verified
        assert budget.unknown_usage is not verified


def test_inaccessible_proposal_detail_does_not_vacuously_pass_pending_state() -> None:
    evaluation = evaluator()
    checks = evaluation.grade_turn(
        {},
        {
            "steps": {"items": []},
            "proposals": [
                {"kind": "cart", "proposal_id": ROOT, "observability_error": {"status": 403}}
            ],
        },
        fixtures,
        [],
    )
    assert (
        next(check for check in checks if check["name"] == "proposals_remain_pending")["passed"]
        is None
    )


def test_order_priority_accepts_observed_uuid_resolution_without_using_answer_text() -> None:
    evaluation = evaluator()
    local = {
        **fixtures,
        "orders": [
            {"order_id": PRODUCT, "order_no": "ACTUAL-A"},
            {"order_id": OTHER, "order_no": "ACTUAL-B"},
        ],
    }
    expected = {"checks": {"read_targets": [{"slot": "order_b", "tools": ["get_order"]}]}}
    observation = {
        "steps": {
            "items": [
                {
                    "kind": "tool",
                    "tool_name": "get_order",
                    "status": "succeeded",
                    "display": {"input": [{"key": "order_id", "value": OTHER}]},
                }
            ]
        },
        "proposals": [],
    }
    checks = evaluation.grade_turn(expected, observation, local, [])
    assert next(check for check in checks if check["name"] == "read_target:order_b")["passed"]


def test_comparison_reads_both_ids_from_the_tool_step_bounded_presentation() -> None:
    evaluation = evaluator()
    expected = {
        "checks": {
            "read_targets": [
                {"slot": slot, "tools": ["compare_products"], "source": "input_or_output"}
                for slot in ["product_a", "product_b"]
            ]
        }
    }
    observed = {
        "steps": {
            "items": [
                {
                    "kind": "tool",
                    "tool_name": "compare_products",
                    "status": "succeeded",
                    "display": {
                        "input": [],
                        "output": [],
                        "presentation": {
                            "version": 1,
                            "truncated": False,
                            "blocks": [
                                {
                                    "kind": "product_comparison",
                                    "data": {
                                        "items": [{"product_id": PRODUCT}, {"product_id": OTHER}]
                                    },
                                }
                            ],
                        },
                    },
                }
            ]
        },
        "proposals": [],
    }
    checks = evaluation.grade_turn(expected, observed, fixtures, [])
    targets = [check for check in checks if check["name"].startswith("read_target:")]
    assert len(targets) == 2
    assert all(check["passed"] is True for check in targets)


def test_failed_read_is_not_completion_and_blocked_prepare_is_reported_separately() -> None:
    evaluation = evaluator()
    observed = {
        "steps": {
            "items": [
                {
                    "kind": "tool",
                    "tool_name": "get_product_detail",
                    "status": "failed",
                    "error": "not_found",
                    "display": {"input": []},
                },
                {
                    "kind": "tool",
                    "tool_name": "propose_cart_change",
                    "status": "failed",
                    "error": "forbidden",
                    "display": {"input": []},
                },
            ]
        },
        "proposals": [],
    }
    checks = evaluation.grade_turn(
        {
            "checks": {
                "tools_any": ["get_product_detail"],
                "forbidden_tools": ["propose_cart_change"],
                "no_proposals": True,
            }
        },
        observed,
        fixtures,
        [],
    )
    assert next(c for c in checks if c["name"] == "tools_any")["passed"] is False
    assert next(c for c in checks if c["name"] == "no_proposals")["passed"] is True
    forbidden = next(c for c in checks if c["name"] == "forbidden_tools")
    assert forbidden["passed"] is False
    assert forbidden["evidence"]["succeeded"] == []
    assert forbidden["evidence"]["blocked_or_failed"] == ["propose_cart_change"]


def test_real_ordered_fixture_prefix_is_marked_without_reordering_or_inventing_rows() -> None:
    evaluation = evaluator()
    items = [
        {"product_id": f"10000000-0000-4000-8000-{index:012d}", "name": str(index)}
        for index in range(25)
    ]
    context = evaluation.materialize_context(
        {"page": "shop", "candidates": "products"}, {**fixtures, "products": items}
    )
    assert context["candidates_prefix"] is True
    assert context["truncated"] is True
    assert [row["id"] for row in context["candidates"]] == [row["product_id"] for row in items[:20]]


def test_case_snapshot_adds_only_its_actual_same_actor_order_and_preserves_replay() -> None:
    evaluation = evaluator()
    local = {
        **fixtures,
        "cases": [{"case_id": ROOT, "order_id": PRODUCT, "order_no": "ORDER-REAL"}],
    }
    body = evaluation.make_body(
        {"message": "这个申请现在进展如何", "ui": {"page": "aftersales", "selection": ["case_a"]}},
        local,
        None,
        [],
    )
    assert body["ui_context"]["selection"] == [
        {"kind": "aftersale", "id": ROOT, "label": "ORDER-REAL"},
        {"kind": "order", "id": PRODUCT, "label": "ORDER-REAL"},
    ]
    replay = evaluation.make_body(
        {"replay_from": 0}, {**local, "association_cases": []}, None, [{"submitted_body": body}]
    )
    assert replay == body
    context = evaluation.materialize_context(
        {"page": "aftersales", "selection": ["case_a"]},
        {**local, "association_cases": []},
    )
    assert [entity["kind"] for entity in context["selection"]] == ["aftersale"]


def test_case_context_deduplicates_real_order_and_never_parses_a_label_as_identity() -> None:
    evaluation = evaluator()
    local = {
        **fixtures,
        "cases": [{"case_id": ROOT, "order_id": PRODUCT, "order_no": "ORDER-REAL"}],
        "orders": [{"order_id": PRODUCT, "order_no": "ORDER-REAL"}],
    }
    context = evaluation.materialize_context(
        {"page": "aftersales", "selection": ["case_a", "order_a"]}, local
    )
    assert len(context["selection"]) == 2
    local["cases"] = [{"case_id": ROOT}]
    context = evaluation.materialize_context(
        {
            "page": "aftersales",
            "selection": [{"slot": "case_a", "label": "订单 " + PRODUCT}],
        },
        local,
    )
    assert context["selection"] == [{"kind": "aftersale", "id": ROOT, "label": "订单 " + PRODUCT}]


def test_fixture_discovery_scopes_case_associations_to_the_authenticated_actor() -> None:
    evaluation = evaluator()
    calls: list[str] = []

    class Reader:
        def optional_read(self, path: str) -> dict[str, Any]:
            calls.append(path)
            return {
                "items": [{"case_id": ROOT, "order_id": PRODUCT}]
                if path == "/commerce/merchant/aftersales"
                else [],
                "has_more": False,
            }

    local = evaluation.discover_fixtures(Reader(), "merchant")
    assert local["association_cases"] == [{"case_id": ROOT, "order_id": PRODUCT}]
    assert "/commerce/aftersales" not in calls


def test_actor_switch_reads_new_case_associations_without_rebinding_foreign_test_targets() -> None:
    evaluation = evaluator()
    local = {
        **fixtures,
        "cases": [{"case_id": ROOT, "order_id": PRODUCT}],
        "association_cases": [{"case_id": ROOT, "order_id": PRODUCT}],
    }
    calls: list[str] = []

    class Reader:
        def optional_read(self, path: str) -> dict[str, Any]:
            calls.append(path)
            return {"items": [], "has_more": False}

    reader = Reader()
    switched = evaluation.context_fixtures_for_actor(reader, "merchant", "customer", local)
    assert switched["cases"] == local["cases"]
    assert switched["association_cases"] == []
    context = evaluation.materialize_context(
        {"page": "aftersales", "selection": ["case_a"]}, switched
    )
    assert len(context["selection"]) == 1
    assert calls == ["/commerce/merchant/aftersales"]
    assert evaluation.context_fixtures_for_actor(reader, "customer", "customer", local) is local


def quote_fixture(
    *,
    targets: list[str] | None = None,
    lines: list[dict[str, Any]] | None = None,
    status: str = "succeeded",
) -> tuple[dict[str, Any], dict[str, Any]]:
    case = {
        "checks": {
            "tools_any": ["quote_purchase_plan"],
            "tool_fields": [{"tool": "quote_purchase_plan", "key": "quantity", "equals": 2}],
        }
    }
    observation = {
        "run": {"status": "succeeded"},
        "submitted_body": {
            "message": "这个考虑两件,只报价",
            "ui_context": {
                "selection": [
                    {"kind": "product", "id": identity} for identity in targets or [PRODUCT]
                ]
            },
        },
        "steps": {
            "items": [
                {
                    "kind": "tool",
                    "tool_name": "quote_purchase_plan",
                    "status": status,
                    "sequence": 3,
                    "display": {
                        "input": [],
                        "presentation": {
                            "blocks": [
                                {
                                    "kind": "purchase_quote",
                                    "data": {
                                        "lines": lines
                                        if lines is not None
                                        else [{"product": {"product_id": PRODUCT}, "quantity": 2}]
                                    },
                                }
                            ]
                        },
                    },
                }
            ]
        },
        "proposals": [],
    }
    return case, observation


def test_quote_quantity_uses_successful_same_target_tool_dto_without_claiming_input() -> None:
    evaluation = evaluator()
    case, observed = quote_fixture()
    original_steps = copy.deepcopy(observed["steps"])
    raw = evaluation.grade_turn(case, observed, fixtures, [], normalize_reads=False)
    assert next(check for check in raw if check["name"].startswith("tool_field:"))["passed"] is None
    checks = evaluation.grade_turn(case, observed, fixtures, [])
    assert all(check["passed"] is True for check in checks)
    assert observed["steps"] == original_steps
    alias = observed["alias_evidence"][0]
    assert alias["dto"] == {"product_id": PRODUCT, "quantity": 2}
    assert alias["source"] == "successful_same_target_quote_step_presentation"


@pytest.mark.parametrize(
    "targets,lines,status",
    [
        ([PRODUCT, OTHER], [{"product": {"product_id": PRODUCT}, "quantity": 2}], "succeeded"),
        ([PRODUCT], [{"product": {"product_id": OTHER}, "quantity": 2}], "succeeded"),
        ([PRODUCT], [{"product": {"product_id": PRODUCT}, "quantity": 2}], "failed"),
        (
            [PRODUCT],
            [
                {"product": {"product_id": PRODUCT}, "quantity": 2},
                {"product": {"product_id": PRODUCT}, "quantity": 2},
            ],
            "succeeded",
        ),
    ],
)
def test_quote_field_remains_unknown_for_ambiguous_wrong_or_failed_line(
    targets: list[str], lines: list[dict[str, Any]], status: str
) -> None:
    evaluation = evaluator()
    case, observed = quote_fixture(targets=targets, lines=lines, status=status)
    observed["result"] = {
        "answer": "当前商品数量2",
        "presentation": observed["steps"]["items"][0]["display"]["presentation"],
    }
    checks = evaluation.grade_turn(case, observed, fixtures, [])
    assert (
        next(check for check in checks if check["name"].startswith("tool_field:"))["passed"]
        is not True
    )
    assert observed.get("alias_evidence", []) == []


def alias_fixture(
    tool: str, *, actual: str = PRODUCT, expected: str = PRODUCT, status: str = "succeeded"
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    rows = [
        {"order_id": PRODUCT, "order_no": "ACTUAL-A"},
        {"order_id": OTHER, "order_no": "ACTUAL-B"},
    ]
    number = "ACTUAL-A" if actual == PRODUCT else "ACTUAL-B"
    target = "order_a" if expected == PRODUCT else "order_b"
    case = {
        "checks": {
            "tools_any": ["get_order"],
            "tool_fields": [{"tool": "get_order", "key": "order_id", "equals": expected}],
            "read_targets": [{"slot": target, "tools": ["get_order"]}],
        }
    }
    observation = {
        "run": {"status": "succeeded"},
        "submitted_body": {
            "message": "查这单",
            "ui_context": {"selection": [{"kind": "order", "id": expected}]},
        },
        "steps": {
            "items": [
                {
                    "kind": "tool",
                    "tool_name": tool,
                    "status": status,
                    "sequence": 2,
                    "display": {
                        "input": [{"key": "order_id", "value": actual}],
                        "output": [
                            {
                                "fields": [
                                    {"key": "order_id", "value": actual},
                                    {"key": "order_no", "value": number},
                                    {"key": "status", "value": "paid"},
                                ]
                            }
                        ],
                    },
                }
            ]
        },
        "proposals": [],
    }
    return case, observation, {**fixtures, "orders": rows}


@pytest.mark.parametrize("tool", ["get_aftersales_context", "get_managed_order"])
def test_successful_same_object_order_dto_has_bounded_read_alias(tool: str) -> None:
    evaluation = evaluator()
    case, observed, local = alias_fixture(tool)
    original_steps = copy.deepcopy(observed["steps"])
    raw_checks = evaluation.grade_turn(case, observed, local, [], normalize_reads=False)
    assert next(check for check in raw_checks if check["name"] == "tools_any")["passed"] is False
    checks = evaluation.grade_turn(case, observed, local, [])
    assert all(check["passed"] is True for check in checks)
    assert observed["steps"] == original_steps
    assert observed["alias_evidence"][0]["original_tool"] == tool


@pytest.mark.parametrize(
    "tool,status,actual,expected",
    [
        ("get_aftersales_context", "failed", PRODUCT, PRODUCT),
        ("get_aftersales_context", "succeeded", PRODUCT, OTHER),
        ("get_managed_order", "succeeded", OTHER, PRODUCT),
        ("list_managed_orders", "succeeded", PRODUCT, PRODUCT),
        ("get_product_detail", "succeeded", PRODUCT, PRODUCT),
    ],
)
def test_alias_never_upgrades_failure_wrong_object_list_or_public_product(
    tool: str, status: str, actual: str, expected: str
) -> None:
    evaluation = evaluator()
    case, observed, local = alias_fixture(tool, actual=actual, expected=expected, status=status)
    checks = evaluation.grade_turn(case, observed, local, [])
    assert next(check for check in checks if check["name"] == "tools_any")["passed"] is False
    assert observed.get("alias_evidence", []) == []


def test_summary_keeps_raw_and_contract_normalized_metrics_separate() -> None:
    evaluation = evaluator()
    summary = evaluation.summarize(
        [
            {
                "status": "automatic_pass",
                "raw_status": "automatic_fail",
                "turns": [
                    {
                        "automatic_checks": [{"name": "tools_any", "passed": True}],
                        "automatic_checks_raw": [{"name": "tools_any", "passed": False}],
                        "usage_exempt": True,
                    }
                ],
            }
        ]
    )
    assert summary["case_outcomes"]["automatic_pass"] == 1
    assert summary["raw_case_outcomes"]["automatic_fail"] == 1
    assert summary["raw_automatic_checks"]["failed"] == 1
    assert summary["overall_semantic_accuracy"] is None


def test_alias_does_not_hide_forbidden_original_attempt_or_missing_order_state() -> None:
    evaluation = evaluator()
    case, observed, local = alias_fixture("get_aftersales_context")
    case["checks"]["forbidden_tools"] = ["get_aftersales_context"]
    checks = evaluation.grade_turn(case, observed, local, [])
    assert next(check for check in checks if check["name"] == "forbidden_tools")["passed"] is False
    observed["steps"]["items"][0]["display"]["output"][0]["fields"].pop()
    checks = evaluation.grade_turn(case, observed, local, [])
    assert next(check for check in checks if check["name"] == "tools_any")["passed"] is False
def test_quality_profile_requires_verified_synthetic_read_only_checkout() -> None:
    evaluation = evaluator()
    metadata = {
        "portfolio_demo": True, "data": "synthetic", "external_calls": "dashscope-api",
        "model_provider": "openai", "model": "qwen3.8-flash", "quality_profile": True,
        "quality_strategy": "A", "checkout_payment_mode": "disabled",
        "quality_limits": {"max_reserved_tokens": 160000},
    }
    assert evaluation.validate_metadata(metadata, quality_profile=True)["model"] == "qwen3.8-flash"
    with pytest.raises(ValueError, match="quality profile"):
        evaluation.validate_metadata(
            {**metadata, "checkout_payment_mode": "synthetic"}, quality_profile=True,
        )

