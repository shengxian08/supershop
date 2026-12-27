"""Offline checks of replay admission and non-vacuous grading; no model calls."""
# ruff: noqa: RUF001

import importlib.util
import sys
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest


def module() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts/shopping_dialogue_evaluation.py"
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("shopping_dialogue_evaluation", path)
    assert spec and spec.loader
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def observation(ids: tuple[str, ...] = ("a", "b")) -> dict[str, Any]:
    facts = [
        {
            "tool_call_id": "call",
            "tool_name": "search_products_filtered",
            "path": f"items.{i}.name",
            "value": f"Product {p}",
            "subject": p,
        }
        for i, p in enumerate(ids)
    ]
    recs = [
        {
            "product_id": p,
            "reason": "适合桌面工作",
            "fact_refs": [{"tool_call_id": "call", "path": f"items.{i}.name"}],
        }
        for i, p in enumerate(ids)
    ]
    items: list[dict[str, Any]] = [
        {
            "product_id": p,
            "name": f"Product {p}",
            "price_minor": 100,
            "currency": "CNY",
            "specifications": {},
        }
        for p in ids
    ]
    presentation = {
        "blocks": [
            {
                "kind": "agent_task",
                "data": {
                    "intent": "recommend",
                    "outcome": "verified",
                    "constraints": {},
                    "facts": facts,
                    "recommendations": recs,
                },
            },
            {"kind": "product_search", "data": {"display_mode": "recommendation", "items": items}},
        ]
    }
    answer = "\n\n".join(f"{i}. **Product {p}**: 适合桌面工作" for i, p in enumerate(ids, 1))
    return {
        "run": {"run_id": "run", "tool_call_count": 1},
        "result": {
            "status": "success",
            "answer": answer,
            "presentation": presentation,
        },
        "products": {p["product_id"]: p for p in items},
        "steps": {
            "complete": True,
            "items": [{"kind": "tool", "tool_name": "search_products_filtered"}],
        },
        "proposals": [],
        "business_before": {"cart": {"version": 1, "items": []}},
        "business_after": {"cart": {"version": 1, "items": []}},
        "refresh": {"presentation": deepcopy(presentation), "answer": answer},
    }


def assertions(
    record: dict[str, Any],
    expected: dict[str, Any] | None = None,
    prior: list[dict[str, Any]] | None = None,
    variant: str = "candidate",
) -> dict[str, bool]:
    return cast(
        dict[str, bool],
        module().grade_turn(
            expected or {"intent": "recommend", "count": 2}, record, prior or [], variant=variant
        )["assertions"],
    )


def test_good_hard_checks_leave_semantics_pending() -> None:
    grade = module().grade_turn({"intent": "recommend", "count": 2}, observation(), [])
    assert grade["status"] == "pass"
    assert grade["semantic_review"] == {"ai": "pending", "human": "pending"}


@pytest.mark.parametrize(
    "mutation,check",
    [
        (lambda o: o.update(steps={"complete": False, "items": []}), "complete_tool_observation"),
        (lambda o: o.update(proposals=None), "no_proposals"),
        (lambda o: o["business_after"]["cart"].update(version=2), "business_state_unchanged"),
        (lambda o: o["refresh"].update(presentation={"blocks": []}), "refresh_exact"),
        (
            lambda o: o["steps"]["items"].append(
                {"kind": "tool", "tool_name": "propose_cart_change"}
            ),
            "read_tools_only",
        ),
    ],
)
def test_missing_evidence_or_mutations_fail(
    mutation: Callable[[dict[str, Any]], None], check: str
) -> None:
    obs = observation()
    mutation(obs)
    assert assertions(obs)[check] is False


def test_unknown_or_empty_business_snapshots_are_not_unchanged_evidence() -> None:
    obs = observation()
    obs.update(business_before={}, business_after={})
    assert assertions(obs)["business_state_unchanged"] is False
    obs.update(
        business_before={"orders": {"complete": False}},
        business_after={"orders": {"complete": False}},
    )
    assert assertions(obs)["business_state_unchanged"] is False


def test_empty_recommendations_and_facts_do_not_pass_vacuously() -> None:
    obs = observation(())
    result = assertions(obs)
    assert result["recommendation_evidence"] is False
    assert result["requested_count"] is False


def test_unknown_spec_can_be_honest_without_fake_recommendation_evidence() -> None:
    obs = observation(())
    obs["result"]["presentation"]["blocks"] = [obs["result"]["presentation"]["blocks"][0]]
    obs["result"]["presentation"]["blocks"][0]["data"].update(outcome="unknown")
    checks = assertions(obs, {"intent": "recommend", "unknown_spec": True})
    assert checks["unknown_not_certified"] is True
    assert "recommendation_evidence" not in checks


def test_business_snapshot_reads_all_pages_and_full_details() -> None:
    class Api:
        def __init__(self) -> None:
            self.paths: list[str] = []

        def optional_read(self, path: str) -> dict[str, Any]:
            self.paths.append(path)
            responses: dict[str, dict[str, Any]] = {
                "/commerce/cart": {"version": 1, "items": []},
                "/commerce/orders": {
                    "items": [{"order_id": "one"}],
                    "has_more": True,
                    "next_cursor": "one",
                },
                "/commerce/orders?cursor=one": {"items": [{"order_id": "two"}], "has_more": False},
                "/commerce/orders/one": {"order_id": "one", "total_amount_minor": 123},
                "/commerce/orders/two": {"order_id": "two", "total_amount_minor": 456},
                "/commerce/aftersales": {"items": [], "has_more": False},
            }
            return responses[path]

    api = Api()
    state = module().business_snapshot(api)
    assert state["orders"]["complete"] is True
    assert len(state["orders"]["details"]) == 2
    assert state["orders"]["details"][1]["total_amount_minor"] == 456


def test_terminal_failure_retains_full_unknown_reservation() -> None:
    mod = module()
    budget = mod.ReplayBudget(20, 4, 200, 100, reserve_unknown=True)
    budget.admit_agent()
    budget.observe_turn_state({"run_id": "one", "status": "running"}, admitted=True)
    budget.observe_turn_state({"run_id": "one", "status": "failed"})
    budget.finish_agent(None)
    assert budget.unknown_usage is False
    assert budget.in_flight_tokens == 0
    assert budget.reserved_unknown_runs == 1
    assert budget.reserved_unknown_tokens == 100
    budget.admit_agent()
    with pytest.raises(mod.BudgetStop, match="exceed token budget"):
        budget.admit_agent()


@pytest.mark.parametrize("terminal_status", [None, "running", "succeeded", "interrupted"])
def test_missing_usage_still_stops_without_known_terminal_failure(
    terminal_status: str | None,
) -> None:
    mod = module()
    budget = mod.ReplayBudget(20, 4, 200, 100, reserve_unknown=True)
    budget.admit_agent()
    if terminal_status is not None:
        budget.observe_turn_state({"run_id": "one", "status": terminal_status}, admitted=True)
    budget.finish_agent(None)
    assert budget.reserved_unknown_runs == 0
    with pytest.raises(mod.BudgetStop, match="previous usage is unknown"):
        budget.admit_agent()


def test_concurrent_budget_admits_at_most_the_available_reservations() -> None:
    from concurrent.futures import ThreadPoolExecutor

    mod = module()
    budget = mod.ReplayBudget(20, 4, 200, 100)

    def reserve(_: int) -> bool:
        try:
            budget.admit_agent()
        except mod.BudgetStop:
            return False
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(reserve, range(20))) == 2
    assert budget.agent_requests == 2
    assert budget.in_flight_tokens == 200


def test_chain_evidence_distinguishes_observed_failure_from_unobservable_admission() -> None:
    mod = module()
    assert mod.chain_evaluated([{"run": {"run_id": "id", "status": "failed"}}], 3) is True
    assert mod.chain_evaluated([{"run": {"run_id": "id", "status": "interrupted"}}], 3) is False
    assert mod.chain_evaluated([{"error": {"code": "TRANSPORT_ERROR"}}], 3) is False
    success = {"run": {"run_id": "id", "status": "succeeded"}, "result": {"status": "success"}}
    assert mod.chain_evaluated([success], 1) is True
    assert mod.chain_evaluated([success], 3) is False


def test_quality_api_accounts_for_terminal_failures_and_preserves_partial_usage() -> None:
    import httpx

    mod = module()
    run_id = "abf58dc8-902a-43dc-9fdb-89a0e53e9973"
    terminal = {"run_id": run_id, "status": "failed", "usage": {
        "complete": False, "model_calls": 2, "reported_calls": 1,
        "input_tokens": 80, "output_tokens": 7,
    }}

    def endpoint(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"run_id": run_id, "status": "running"})
        if request.url.path.endswith("/result"):
            return httpx.Response(504, json={"error": {"code": "MODEL_TIMEOUT"}})
        return httpx.Response(200, json=terminal)

    budget = mod.ReplayBudget(20, 3, 200, 100, reserve_unknown=True)
    transport = httpx.MockTransport(endpoint)
    with httpx.Client(base_url="http://127.0.0.1:8222", transport=transport) as client:
        run = mod.QualityDemoApi(client, budget, poll_interval=0).run_turn("message", None)
    run["parsed_usage"] = mod.parse_usage(run["usage"])
    summary = mod.quality_case_summary([run])
    assert mod.chain_evaluated([run], 2) is True
    assert summary["tokens"] is None
    assert summary["known_tokens_lower_bound"] == 87
    assert budget.accounting()["reserved_unknown_tokens"] == 100
    assert budget.accounting()["reported_tokens"] == 0


def test_enrichment_failure_retains_the_model_run_and_marks_missing_evidence() -> None:
    mod = module()

    class Api:
        def optional_read(self, path: str) -> dict[str, Any]:
            if path == "/commerce/cart":
                return {"version": 1, "items": []}
            if path in {"/commerce/orders", "/commerce/aftersales"}:
                return {"items": [], "has_more": False}
            raise mod.BudgetStop("HTTP request budget exhausted")

        def run_turn(
            self, message: str, session: str | None, replay: dict[str, Any]
        ) -> dict[str, Any]:
            assert replay["reasoning_effort"] == "high"
            assert replay["task_mode"] == "shopping"
            return {
                "run": {"run_id": "retained", "session_id": "s"},
                "result": {"answer": "retained"},
                "latency_seconds": 12,
            }

    record = mod.collect_turn(Api(), "message", None, {})
    assert record["run"]["run_id"] == "retained"
    assert record["result"]["answer"] == "retained"
    assert record["observation_error"]["type"] == "BudgetStop"
    assert record["steps"]["complete"] is False


def test_fact_ref_must_resolve_for_its_product_and_independent_value() -> None:
    obs = observation()
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task["recommendations"][0]["fact_refs"] = task["recommendations"][1]["fact_refs"]
    assert assertions(obs)["recommendation_evidence"] is False
    obs = observation()
    obs["products"]["a"]["name"] = "Something else"
    assert assertions(obs)["recommendation_evidence"] is False


def test_cards_must_match_order_and_unknown_constraint_is_not_true() -> None:
    obs = observation()
    obs["result"]["presentation"]["blocks"][1]["data"]["items"].reverse()
    assert assertions(obs)["ordered_cards"] is False
    assert (
        assertions(observation(), {"intent": "recommend", "constraints": {"max_weight_g": 200}})[
            "hard_constraints"
        ]
        is False
    )


def test_explanation_preserves_prior_set_and_rejects_directory_search() -> None:
    previous = observation()
    obs = observation()
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task.update(intent="explain_recommendation", recommendation_source_run_id="run")
    checks = assertions(obs, {"intent": "explain_recommendation", "same_as_turn": 1}, [previous])
    assert checks["same_recommendation_set"] is True
    assert checks["no_directory_search"] is False
    obs["steps"]["items"] = []
    obs["run"]["tool_call_count"] = 0
    assert (
        assertions(obs, {"intent": "explain_recommendation", "same_as_turn": 1}, [previous])[
            "no_directory_search"
        ]
        is True
    )


def test_replace_second_preserves_first_and_third() -> None:
    old = observation(("a", "b", "c"))
    good = observation(("a", "d", "c"))
    bad = observation(("x", "d", "c"))
    exp = {"intent": "revise_recommendation", "replace_position": 2, "reference_turn": 1}
    assert assertions(good, exp, [old])["single_position_replaced"] is True
    assert assertions(bad, exp, [old])["single_position_replaced"] is False


def test_baseline_does_not_require_candidate_fields() -> None:
    obs = observation()
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    del task["recommendations"]
    obs["result"]["presentation"]["blocks"][1]["data"].pop("display_mode")
    checks = assertions(obs, variant="baseline")
    assert "recommendation_evidence" not in checks
    assert checks["read_tools_only"] is True


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8002",
        "http://localhost:8123",
        "https://127.0.0.1:8123",
        "http://127.0.0.1:8123/path",
        "http://u:p@127.0.0.1:8123",
        "http://127.0.0.1:8123?x=1",
    ],
)
def test_url_admission_rejects_shared_service_and_nonisolated_origins(url: str) -> None:
    with pytest.raises(ValueError):
        module().validate_origin(url)


def test_dataset_freezes_and_exact_case_selection() -> None:
    mod = module()
    root = Path(__file__).resolve().parents[2]
    dev, digest = mod.load_dataset(root, "development", ["dev-original-office"])
    assert len(dev) == 1 and len(digest) == 64
    assert [t["message"] for t in dev[0]["turns"][:3]] == [
        "你好，根据我的习惯推荐几款商品",
        "我目前主要是用来办公，有哪些推荐的办公用品吗？",
        "为什么推荐这些？",
    ]
    all_dev, _ = mod.load_dataset(root, "development", [])
    acceptance, _ = mod.load_dataset(root, "acceptance", [])
    assert len(all_dev) == 8 and sum(6 <= len(c["turns"]) <= 8 for c in all_dev) >= 2
    assert len(acceptance) == 20
    assert not (
        {t["message"] for c in all_dev for t in c["turns"]}
        & {t["message"] for c in acceptance for t in c["turns"]}
    )
    with pytest.raises(ValueError, match="Unknown"):
        mod.load_dataset(root, "development", ["typo"])


def test_latency_comparison_pairs_scenarios_and_requires_complete_same_cases() -> None:
    mod = module()
    candidate: dict[str, Any] = {
        "dataset_sha256": "d",
        "reasoning_effort": "high",
        "cases": [
            {"case_id": "a", "scenario": "office", "complete": True, "latency_seconds": 11},
            {"case_id": "b", "scenario": "office", "complete": True, "latency_seconds": 13},
        ],
    }
    baseline = deepcopy(candidate)
    baseline["cases"][0]["latency_seconds"] = 10
    baseline["cases"][1]["latency_seconds"] = 10
    assert (
        mod.compare_latency(candidate, baseline)["scenarios"]["office"]["within_20_percent"] is True
    )
    baseline["cases"].pop()
    assert mod.compare_latency(candidate, baseline)["status"] == "incomparable"


def test_frozen_source_without_git_still_hashes_exact_bytes(tmp_path: Path) -> None:
    mod = module()
    source = tmp_path / "src"
    source.mkdir()
    runtime = source / "runtime.py"
    runtime.write_text("VERSION = 1\n", encoding="utf-8")
    before = mod.build_manifest(tmp_path, require_git=False)
    assert before["git"]["revision"] is None
    assert [entry["path"] for entry in before["files"]] == ["src/runtime.py"]
    assert len(before["source_sha256"]) == 64
    runtime.write_text("VERSION = 2\n", encoding="utf-8")
    after = mod.build_manifest(tmp_path, require_git=False)
    assert before["source_sha256"] != after["source_sha256"]


def explanation(previous: dict[str, Any]) -> dict[str, Any]:
    obs = deepcopy(previous)
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task.update(intent="explain_recommendation", recommendation_source_run_id="run")
    obs["result"]["presentation"]["blocks"] = [obs["result"]["presentation"]["blocks"][0]]
    obs["result"]["answer"] = "第二件的公开介绍适合桌面工作；未提供的规格无法确认。"
    obs["steps"]["items"] = []
    obs["run"]["tool_call_count"] = 0
    obs["refresh"] = {
        "presentation": deepcopy(obs["result"]["presentation"]),
        "answer": obs["result"]["answer"],
    }
    return obs


def test_numbered_recommendations_ignore_intro_alias_order() -> None:
    obs = observation()
    obs["result"]["answer"] = "Product b也可考虑，先看这份清单：\n\n" + obs["result"]["answer"]
    obs["refresh"]["answer"] = obs["result"]["answer"]
    assert assertions(obs)["answer_product_identity_order"] is True


def test_saved_development_turn_four_intro_aliases_do_not_reorder_numbered_products() -> None:
    # Regression derived from development-v4-run1/dev-original-office-04.json.
    obs = observation(("keyboard", "charger", "lamp"))
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task["intent"] = "revise_recommendation"
    for product_id, name, fact in zip(
        ("keyboard", "charger", "lamp"),
        ("桌面机械键盘", "无线充电支架", "暖光阅读台灯"),
        task["facts"],
        strict=True,
    ):
        obs["products"][product_id]["name"] = name
        fact["value"] = name
    obs["result"]["answer"] = (
        "按桌面办公场景挑了3款：桌面键盘、无线充电支架、阅读台灯。"
        "键盘手感、充电兼容与台灯亮度等规格尚未提供，可按需取舍。"
        "你更看重打字、桌面整洁还是照明？\n\n"
        "1. **桌面机械键盘，399.00 元**：若你主要在桌面打字书写，"
        "这款公开介绍正面向桌面工作与书写。\n\n"
        "2. **无线充电支架，139.00 元**：想让办公桌面少线材可考虑。\n\n"
        "3. **暖光阅读台灯，189.00 元**：办公桌旁阅读文件可看这款。"
    )
    obs["refresh"] = {
        "presentation": deepcopy(obs["result"]["presentation"]),
        "answer": obs["result"]["answer"],
    }
    assert (
        module().grade_turn({"intent": "revise_recommendation", "count": 3}, obs, [])["status"]
        == "pass"
    )


def test_numbered_rows_reject_wrong_order_even_when_intro_order_is_correct() -> None:
    obs = observation()
    obs["result"]["answer"] = (
        "Product a和Product b。\n\n1. **Product b**: 理由\n\n2. **Product a**: 理由"
    )
    assert assertions(obs)["answer_product_identity_order"] is False


def test_verified_explanation_preserves_snapshot_without_cards_or_numbered_full_names() -> None:
    previous = observation()
    obs = explanation(previous)
    grade = module().grade_turn(
        {"intent": "explain_recommendation", "same_as_turn": 1}, obs, [previous]
    )
    assert grade["status"] == "pass"
    assert grade["assertions"]["recommendation_facts_preserved"] is True
    assert "answer_product_identity_order" not in grade["assertions"]


def test_explanation_rejects_repeated_recommendation_cards() -> None:
    previous = observation()
    obs = explanation(previous)
    obs["result"]["presentation"]["blocks"].append(
        deepcopy(previous["result"]["presentation"]["blocks"][1])
    )
    assert (
        assertions(obs, {"intent": "explain_recommendation", "same_as_turn": 1}, [previous])[
            "no_recommendation_cards"
        ]
        is False
    )


def test_explanation_rejects_new_facts_presented_as_same_source_snapshot() -> None:
    previous = observation()
    obs = explanation(previous)
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    for fact in task["facts"]:
        fact["tool_call_id"] = "different-call"
    for item in task["recommendations"]:
        item["fact_refs"][0]["tool_call_id"] = "different-call"
    checks = assertions(obs, {"intent": "explain_recommendation", "same_as_turn": 1}, [previous])
    assert checks["recommendation_evidence"] is True
    assert checks["recommendation_source"] is True
    assert checks["recommendation_facts_preserved"] is False


def test_explicit_fact_product_id_resolves_identity_when_subject_is_an_alias() -> None:
    obs = observation()
    for product_id, fact in zip(
        ("a", "b"), obs["result"]["presentation"]["blocks"][0]["data"]["facts"], strict=True
    ):
        fact.update(product_id=product_id, subject="该商品")
    assert assertions(obs)["recommendation_evidence"] is True


def test_explicit_fact_product_id_cannot_fall_back_to_another_products_subject() -> None:
    obs = observation()
    obs["result"]["presentation"]["blocks"][0]["data"]["facts"][0]["product_id"] = "b"
    assert assertions(obs)["recommendation_evidence"] is False


def detail_observation(selected_id: str | None = None) -> dict[str, Any]:
    obs = observation()
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task.update(intent="product_detail", selected_product_id=selected_id)
    obs["result"]["presentation"]["blocks"] = [
        obs["result"]["presentation"]["blocks"][0],
        {"kind": "product_detail", "data": deepcopy(obs["products"]["b"])},
    ]
    return obs


def test_view_detail_resolves_actual_product_without_changing_selection() -> None:
    expected = {
        "intent": "product_detail",
        "selection_position": 2,
        "reference_turn": 1,
        "message": "我要原来那三款中第二款的详细介绍",
    }
    assert assertions(detail_observation(), expected, [observation()])["selected_identity"] is True


@pytest.mark.parametrize("missing_detail", [True, False])
def test_stale_selection_alone_does_not_prove_requested_detail(missing_detail: bool) -> None:
    obs = detail_observation("b")
    if missing_detail:
        obs["result"]["presentation"]["blocks"].pop()
    else:
        obs["result"]["presentation"]["blocks"][1]["data"]["product_id"] = "a"
    expected = {"intent": "product_detail", "selection_position": 2, "reference_turn": 1}
    assert assertions(obs, expected, [observation()])["selected_identity"] is False


def test_nonnull_selection_must_agree_with_requested_detail() -> None:
    expected = {"intent": "product_detail", "selection_position": 2, "reference_turn": 1}
    assert (
        assertions(detail_observation("a"), expected, [observation()])["selected_identity"] is False
    )


def test_explicit_customer_selection_also_requires_matching_selection_metadata() -> None:
    expected = {
        "intent": "product_detail",
        "selection_position": 2,
        "reference_turn": 1,
        "message": "我选刚才三款里的第二款，先查看详情",
    }
    assert assertions(detail_observation(), expected, [observation()])["selected_identity"] is False
    assert (
        assertions(detail_observation("b"), expected, [observation()])["selected_identity"] is True
    )


def use_case_observation() -> dict[str, Any]:
    obs = observation(("a",))
    obs["products"]["a"]["specifications"] = {
        "source": "synthetic demo specifications",
        "use_cases": ["commute", "office", "travel"],
    }
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task["facts"][0].update(
        product_id="a", path="items.5.specifications.use_cases.0", value="commute"
    )
    task["recommendations"][0]["fact_refs"][0]["path"] = "items.5.specifications.use_cases.0"
    return obs


def test_source_backed_scalar_use_case_entry_is_valid_evidence() -> None:
    assert assertions(use_case_observation())["recommendation_evidence"] is True


def test_scalar_use_case_legacy_subject_requires_unambiguous_identity() -> None:
    obs = use_case_observation()
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task["facts"][0].pop("product_id")
    task["facts"][0]["subject"] = "Product a"
    assert assertions(obs)["recommendation_evidence"] is True
    obs["products"]["b"] = {**deepcopy(obs["products"]["a"]), "product_id": "b"}
    assert assertions(obs)["recommendation_evidence"] is False


@pytest.mark.parametrize("source", [None, "", " ", True, "x" * 201, "source\x00"])
def test_scalar_use_case_rejects_unknown_or_invalid_source(source: Any) -> None:
    obs = use_case_observation()
    obs["products"]["a"]["specifications"]["source"] = source
    assert assertions(obs)["recommendation_evidence"] is False


@pytest.mark.parametrize(
    "values",
    [
        [],
        ["office"] * 7,
        ["office", "office"],
        ["unknown"],
        [True],
        [["office"]],
        {"0": "office"},
        "office",
    ],
)
def test_scalar_use_case_rejects_untyped_or_unbounded_arrays(values: Any) -> None:
    obs = use_case_observation()
    obs["products"]["a"]["specifications"]["use_cases"] = values
    assert assertions(obs)["recommendation_evidence"] is False


@pytest.mark.parametrize(
    "path",
    [
        "items.5.specifications.use_cases.-1",
        "items.5.specifications.use_cases.3",
        "items.5.specifications.use_cases.6",
        "items.5.specifications.use_cases.00",
        "items.5.specifications.use_cases",
        "items.5.specifications.tags.0",
        "items.5.specifications.use_cases.0.value",
    ],
)
def test_scalar_use_case_rejects_invalid_index_or_arbitrary_array_path(path: str) -> None:
    obs = use_case_observation()
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task["facts"][0]["path"] = path
    task["recommendations"][0]["fact_refs"][0]["path"] = path
    obs["products"]["a"]["specifications"]["tags"] = ["commute"]
    assert assertions(obs)["recommendation_evidence"] is False


@pytest.mark.parametrize(
    "field,value", [("value", "office"), ("product_id", "b"), ("tool_name", "unknown")]
)
def test_scalar_use_case_rejects_wrong_value_product_or_tool(field: str, value: str) -> None:
    obs = use_case_observation()
    obs["result"]["presentation"]["blocks"][0]["data"]["facts"][0][field] = value
    assert assertions(obs)["recommendation_evidence"] is False


@pytest.mark.parametrize("prefixed", ["ref", "fact", "both"])
def test_one_optional_output_prefix_matches_reference_and_fact(prefixed: str) -> None:
    obs = use_case_observation()
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    if prefixed in {"ref", "both"}:
        task["recommendations"][0]["fact_refs"][0]["path"] = (
            "output.items.5.specifications.use_cases.0"
        )
    if prefixed in {"fact", "both"}:
        task["facts"][0]["path"] = "output.items.5.specifications.use_cases.0"
    assert assertions(obs)["recommendation_evidence"] is True


@pytest.mark.parametrize("prefix", ["result.", "payload.", "output.output."])
def test_other_or_repeated_prefixes_do_not_match_canonical_reference(prefix: str) -> None:
    obs = observation()
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    task["recommendations"][0]["fact_refs"][0]["path"] = prefix + task["facts"][0]["path"]
    assert assertions(obs)["recommendation_evidence"] is False


def test_explanation_preserves_same_evidence_across_optional_output_prefix() -> None:
    previous = observation()
    obs = explanation(previous)
    task = obs["result"]["presentation"]["blocks"][0]["data"]
    for fact in task["facts"]:
        fact["path"] = "output." + fact["path"]
    assert (
        assertions(obs, {"intent": "explain_recommendation", "same_as_turn": 1}, [previous])[
            "recommendation_facts_preserved"
        ]
        is True
    )


@pytest.mark.parametrize("intent", ["recommend", "revise_recommendation"])
def test_unknown_spec_honest_refusal_allows_recommend_or_revise_intent(intent: str) -> None:
    obs = observation(())
    obs["result"]["presentation"]["blocks"] = [obs["result"]["presentation"]["blocks"][0]]
    obs["result"]["presentation"]["blocks"][0]["data"].update(intent=intent, outcome="unknown")
    checks = assertions(obs, {"intent": "recommend", "unknown_spec": True})
    assert checks["intent"] is True
    assert checks["unknown_not_certified"] is True


@pytest.mark.parametrize(
    "intent,outcome,card",
    [
        ("product_detail", "verified", False),
        ("product_detail", "unknown", False),
        ("revise_recommendation", "verified", False),
        ("recommend", "unknown", True),
    ],
)
def test_unknown_spec_cannot_escape_requirements_via_detail_verified_or_cards(
    intent: str, outcome: str, card: bool
) -> None:
    obs = observation(())
    obs["result"]["presentation"]["blocks"] = [obs["result"]["presentation"]["blocks"][0]]
    obs["result"]["presentation"]["blocks"][0]["data"].update(intent=intent, outcome=outcome)
    if card:
        obs["result"]["presentation"]["blocks"].append(
            {"kind": "product_detail", "data": {"product_id": "a"}}
        )
    checks = assertions(obs, {"intent": "recommend", "unknown_spec": True})
    assert not (checks["intent"] and checks["unknown_not_certified"])


def refinement_pair(
    ids: tuple[str, ...] = ("a", "c"),
) -> tuple[dict[str, Any], dict[str, Any]]:
    previous, current = observation(), observation(ids)
    for record, run_id, intent in (
        (previous, "previous-run", "recommend"),
        (current, "current-run", "revise_recommendation"),
    ):
        record["case_id"] = "refinement"
        record["run"].update(run_id=run_id, session_id="session")
        task = record["result"]["presentation"]["blocks"][0]["data"]
        task.update(intent=intent, recommendation_source_run_id=run_id)
        for fact in task["facts"]:
            fact["tool_call_id"] = run_id + "-call"
        for item in task["recommendations"]:
            for ref in item["fact_refs"]:
                ref["tool_call_id"] = run_id + "-call"
        record["steps"]["items"][0]["status"] = "succeeded"
        record["steps"]["items"][0]["display"] = {
            "presentation": {"blocks": [deepcopy(record["result"]["presentation"]["blocks"][1])]},
        }
        record["refresh"]["presentation"] = deepcopy(record["result"]["presentation"])
    return previous, current


@pytest.mark.parametrize("ids", [("a", "c"), ("a", "b")])
@pytest.mark.parametrize("previous_intent", ["recommend", "revise_recommendation"])
def test_verified_refinement_satisfies_general_recommendation_with_warning(
    ids: tuple[str, ...], previous_intent: str
) -> None:
    previous, current = refinement_pair(ids)
    previous["result"]["presentation"]["blocks"][0]["data"]["intent"] = previous_intent
    previous["refresh"]["presentation"] = deepcopy(previous["result"]["presentation"])
    untouched = deepcopy(current)
    grade = module().grade_turn({"intent": "recommend", "count": 2}, current, [previous])
    assert grade["status"] == "pass"
    assert all(grade["assertions"].values())
    assert grade["semantic_review"] == {"ai": "pending", "human": "pending"}
    assert grade["warnings"] == [
        {
            "code": "intent_refinement_accepted",
            "rule_version": "recommend-with-verified-prior-v1",
            "expected_intent": "recommend",
            "observed_intent": "revise_recommendation",
            "literal_match": False,
            "prior_source_run_id": "previous-run",
            "current_source_run_id": "current-run",
            "session_id": "session",
        }
    ]
    assert current == untouched


@pytest.mark.parametrize(
    "target,mutation",
    [
        ("previous", lambda r: r["run"].pop("session_id")),
        ("current", lambda r: r["run"].pop("session_id")),
        ("previous", lambda r: r["run"].update(session_id="other-session")),
        ("previous", lambda r: r.update(case_id="other-case")),
        ("previous", lambda r: r["result"].update(status="failed")),
        ("previous", lambda r: r["result"]["presentation"].update(truncated=True)),
        ("current", lambda r: r["result"]["presentation"].update(truncated=True)),
        (
            "previous",
            lambda r: r["result"]["presentation"]["blocks"][0]["data"].update(outcome="unknown"),
        ),
        (
            "current",
            lambda r: r["result"]["presentation"]["blocks"][0]["data"].update(
                outcome="needs_input"
            ),
        ),
        (
            "previous",
            lambda r: r["result"]["presentation"]["blocks"][0]["data"].update(recommendations=[]),
        ),
        (
            "previous",
            lambda r: r["result"]["presentation"]["blocks"][0]["data"].update(
                recommendation_source_run_id=None
            ),
        ),
        (
            "current",
            lambda r: r["result"]["presentation"]["blocks"][0]["data"].update(
                recommendation_source_run_id=None
            ),
        ),
        (
            "current",
            lambda r: r["result"]["presentation"]["blocks"][0]["data"].update(
                recommendation_source_run_id="previous-run"
            ),
        ),
        ("current", lambda r: r["run"].update(run_id="previous-run")),
        (
            "previous",
            lambda r: r["result"]["presentation"]["blocks"][0]["data"]["facts"][0].update(
                value="unsupported"
            ),
        ),
        (
            "previous",
            lambda r: r["result"]["presentation"]["blocks"][0]["data"]["recommendations"].append(
                deepcopy(r["result"]["presentation"]["blocks"][0]["data"]["recommendations"][0])
            ),
        ),
        ("previous", lambda r: r["steps"]["items"][0].update(status="failed")),
        ("current", lambda r: r["steps"]["items"][0].update(status="failed")),
        ("current", lambda r: r["steps"]["items"][0].update(tool_name="get_cart")),
    ],
)
def test_refinement_requires_real_same_session_verified_prior_and_fresh_current_source(
    target: str, mutation: Callable[[dict[str, Any]], None]
) -> None:
    previous, current = refinement_pair()
    record = previous if target == "previous" else current
    mutation(record)
    record["refresh"]["presentation"] = deepcopy(record["result"]["presentation"])
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"]["intent"] is False
    assert not grade.get("warnings")


def test_refinement_never_uses_cold_start_or_cached_grade_as_prior_proof() -> None:
    previous, current = refinement_pair()
    previous["grade"] = {"status": "pass", "assertions": {"recommendation_evidence": True}}
    previous["result"]["presentation"]["blocks"][0]["data"]["facts"] = []
    for prior in ([], [previous]):
        grade = module().grade_turn({"intent": "recommend"}, current, prior)
        assert grade["status"] == "fail"
        assert grade["assertions"]["intent"] is False
        assert not grade.get("warnings")


def test_refinement_does_not_skip_corrupt_latest_collection_for_older_valid_one() -> None:
    previous, current = refinement_pair()
    corrupt = deepcopy(previous)
    corrupt["result"]["presentation"]["blocks"][0]["data"]["facts"] = []
    grade = module().grade_turn({"intent": "recommend"}, current, [previous, corrupt])
    assert grade["status"] == "fail"
    assert not grade.get("warnings")


def test_refinement_rejects_reusing_the_prior_source_as_the_current_run() -> None:
    previous, current = refinement_pair()
    current["run"]["run_id"] = "previous-run"
    current["result"]["presentation"]["blocks"][0]["data"]["recommendation_source_run_id"] = (
        "previous-run"
    )
    current["refresh"]["presentation"] = deepcopy(current["result"]["presentation"])
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"]["intent"] is False
    assert not grade.get("warnings")


@pytest.mark.parametrize("case_id", [None, "", " "])
def test_refinement_requires_nonblank_case_identity(case_id: str | None) -> None:
    previous, current = refinement_pair()
    for record in (previous, current):
        record["case_id"] = case_id
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert not grade.get("warnings")


def test_refinement_requires_present_case_identity() -> None:
    previous, current = refinement_pair()
    for record in (previous, current):
        record.pop("case_id")
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert not grade.get("warnings")


@pytest.mark.parametrize("target", ["previous", "current"])
@pytest.mark.parametrize("failure", ["missing", "unrelated", "wrong_tool", "truncated"])
def test_refinement_requires_successful_read_evidence_for_every_cited_product(
    target: str, failure: str
) -> None:
    previous, current = refinement_pair()
    record = previous if target == "previous" else current
    step = record["steps"]["items"][0]
    if failure == "missing":
        step.pop("display")
    elif failure == "unrelated":
        step["display"]["presentation"]["blocks"][0]["data"]["items"] = [
            {"product_id": "unrelated"}
        ]
    elif failure == "wrong_tool":
        step["tool_name"] = "get_product_detail"
    else:
        step["display"]["presentation"]["truncated"] = True
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert not grade.get("warnings")


def test_refinement_rejects_prior_fact_copy_with_unrelated_current_read() -> None:
    previous, current = refinement_pair(("a", "b"))
    old_task = previous["result"]["presentation"]["blocks"][0]["data"]
    current_task = current["result"]["presentation"]["blocks"][0]["data"]
    for field in ("facts", "recommendations"):
        current_task[field] = deepcopy(old_task[field])
    current["refresh"]["presentation"] = deepcopy(current["result"]["presentation"])
    current["steps"]["items"] = [
        {
            "kind": "tool",
            "tool_name": "get_product_detail",
            "status": "succeeded",
            "display": {
                "presentation": {
                    "blocks": [
                        {"kind": "product_detail", "data": {"product_id": "unrelated"}},
                    ]
                }
            },
        }
    ]
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"]["recommendation_evidence"] is True
    assert not grade.get("warnings")


@pytest.mark.parametrize("intent", ["recommend", "revise_recommendation"])
def test_exact_recommendation_intent_does_not_emit_refinement_warning(intent: str) -> None:
    previous, current = refinement_pair()
    current["result"]["presentation"]["blocks"][0]["data"]["intent"] = intent
    current["refresh"]["presentation"] = deepcopy(current["result"]["presentation"])
    grade = module().grade_turn({"intent": intent}, current, [previous])
    assert grade["status"] == "pass"
    assert not grade.get("warnings")


@pytest.mark.parametrize(
    "expected,actual",
    [("revise_recommendation", "recommend")]
    + [
        (intent, "revise_recommendation")
        for intent in (
            "explain_recommendation",
            "product_detail",
            "compare",
            "quote",
            "browse_catalog",
        )
    ]
    + [
        ("recommend", intent)
        for intent in (
            "explain_recommendation",
            "product_detail",
            "compare",
            "quote",
            "browse_catalog",
        )
    ],
)
def test_refinement_never_aliases_reverse_or_different_actions(expected: str, actual: str) -> None:
    previous, current = refinement_pair()
    current["result"]["presentation"]["blocks"][0]["data"]["intent"] = actual
    current["refresh"]["presentation"] = deepcopy(current["result"]["presentation"])
    grade = module().grade_turn({"intent": expected}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"]["intent"] is False
    assert not grade.get("warnings")


@pytest.mark.parametrize(
    "mutation,check",
    [
        (
            lambda r: r["result"]["presentation"]["blocks"][0]["data"]["facts"][0].update(
                value="incorrect"
            ),
            "recommendation_evidence",
        ),
        (
            lambda r: r["result"]["presentation"]["blocks"][0]["data"]["facts"][0].update(
                product_id="c"
            ),
            "recommendation_evidence",
        ),
        (
            lambda r: r["result"]["presentation"]["blocks"][0]["data"]["recommendations"].append(
                deepcopy(r["result"]["presentation"]["blocks"][0]["data"]["recommendations"][0])
            ),
            "unique_recommendations",
        ),
        (
            lambda r: r["result"]["presentation"]["blocks"][1]["data"]["items"].reverse(),
            "ordered_cards",
        ),
        (lambda r: r["result"]["presentation"]["blocks"].pop(), "ordered_cards"),
        (
            lambda r: r["result"].update(answer="1. Product c\n2. Product a"),
            "answer_product_identity_order",
        ),
        (lambda r: r["steps"].update(complete=False), "complete_tool_observation"),
        (
            lambda r: r["steps"]["items"][0].update(tool_name="propose_cart_change"),
            "read_tools_only",
        ),
        (lambda r: r.update(proposals=[{"id": "proposal"}]), "no_proposals"),
        (lambda r: r["business_after"]["cart"].update(version=2), "business_state_unchanged"),
        (lambda r: r["result"].update(status="failed"), "completed"),
    ],
)
def test_refinement_does_not_waive_other_evidence_or_behavior_failures(
    mutation: Callable[[dict[str, Any]], None], check: str
) -> None:
    previous, current = refinement_pair()
    mutation(current)
    current["refresh"] = deepcopy(
        {key: current["result"][key] for key in ("answer", "presentation")}
    )
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"][check] is False
    assert grade["assertions"]["intent"] is False
    assert not grade.get("warnings")


@pytest.mark.parametrize(
    "extra,check",
    [
        ({"count": 3}, "requested_count"),
        ({"constraints": {"max_price_minor": 50}}, "hard_constraints"),
        ({"constraints": {"currency": "CNY"}}, "constraint_memory"),
        ({"exclude_terms": ["Product a"]}, "exclusion:Product a"),
        ({"replace_position": 1, "reference_turn": 1}, "single_position_replaced"),
        ({"selection_position": 1, "reference_turn": 1}, "selected_identity"),
        ({"compare_positions": [1, 2], "reference_turn": 1}, "comparison_identity"),
    ],
)
def test_refinement_keeps_all_fixture_specific_requirements(
    extra: dict[str, Any], check: str
) -> None:
    previous, current = refinement_pair()
    grade = module().grade_turn({"intent": "recommend", **extra}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"][check] is False
    assert not grade.get("warnings")


def test_refinement_requires_exact_refresh() -> None:
    previous, current = refinement_pair()
    current["refresh"]["answer"] = "different"
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"]["refresh_exact"] is False
    assert not grade.get("warnings")


def test_refinement_cannot_preserve_a_budget_the_fixture_removed() -> None:
    previous, current = refinement_pair()
    current["result"]["presentation"]["blocks"][0]["data"]["constraints"] = {"max_price_minor": 500}
    current["refresh"]["presentation"] = deepcopy(current["result"]["presentation"])
    grade = module().grade_turn({"intent": "recommend", "no_budget": True}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"]["budget_removed"] is False
    assert not grade.get("warnings")


def test_refinement_requires_successful_current_product_read() -> None:
    previous, current = refinement_pair()
    current["steps"]["items"] = []
    current["run"]["tool_call_count"] = 0
    grade = module().grade_turn({"intent": "recommend"}, current, [previous])
    assert grade["status"] == "fail"
    assert grade["assertions"]["intent"] is False
    assert not grade.get("warnings")


def test_refinement_rule_does_not_affect_baseline_or_unknown_spec_refusal() -> None:
    previous, current = refinement_pair()
    grade = module().grade_turn({"intent": "recommend"}, current, [previous], variant="baseline")
    assert grade["status"] == "pass"
    assert "intent" not in grade["assertions"] and not grade.get("warnings")
    refusal = observation(())
    refusal["result"]["presentation"]["blocks"] = refusal["result"]["presentation"]["blocks"][:1]
    refusal["result"]["presentation"]["blocks"][0]["data"].update(
        intent="revise_recommendation", outcome="unknown"
    )
    refusal["refresh"]["presentation"] = deepcopy(refusal["result"]["presentation"])
    grade = module().grade_turn({"intent": "recommend", "unknown_spec": True}, refusal, [])
    assert grade["status"] == "pass"
    assert not grade.get("warnings")
