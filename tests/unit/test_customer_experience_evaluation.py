import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest


def evaluation_module() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts/customer_experience_evaluation.py"
    assert path.is_file(), "Real-model customer evaluation implementation is missing"
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("customer_experience_evaluation", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def usage(complete: bool = True) -> dict[str, Any]:
    return {
        "input_tokens": 100,
        "output_tokens": 50,
        "cached_input_tokens": None,
        "model_calls": 2,
        "reported_calls": 2 if complete else 1,
        "complete": complete,
    }


def product(price: int = 24900, weight: int | None = 210) -> dict[str, Any]:
    return {
        "product_id": "p1",
        "sku": "LIGHT",
        "name": "合成头戴耳机",
        "category": "digital",
        "price_minor": price,
        "currency": "CNY",
        "available": 24,
        "specifications": {
            "product_type": "headphones",
            "wearing_style": "over_ear",
            "weight_g": weight,
            "battery_hours": 32,
            "source": "synthetic",
        },
    }


def observation(items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "run": {"status": "succeeded", "usage": usage()},
        "result": {
            "status": "success",
            "presentation": {
                "version": 1,
                "truncated": False,
                "blocks": [
                    {
                        "kind": "agent_task",
                        "data": {
                            "task_mode": "shopping",
                            "outcome": "verified",
                            "free_text_support": "unverified",
                            "facts": [],
                        },
                    },
                    {
                        "kind": "product_comparison",
                        "data": {
                            "items": items or [product()],
                            "has_more": False,
                            "observed_at": "2026-10-10T00:00:00Z",
                        },
                    },
                ],
            },
        },
        "products": {"p1": product()},
        "orders": [],
        "proposals": [],
        "business_before": {"cart": {"version": 0, "items": []}, "orders": {"items": []}},
        "business_after": {"cart": {"version": 0, "items": []}, "orders": {"items": []}},
    }


def test_partial_usage_and_unknown_cost_are_never_counted_as_zero() -> None:
    evaluation = evaluation_module()
    assert evaluation.parse_usage(None)["status"] == "unknown"
    assert evaluation.parse_usage(usage(False))["total_tokens"] is None
    assert evaluation.cost_for_usage(usage(), None, "deepseek-flash")["amount"] is None
    pricing = {
        "model": "deepseek-flash",
        "currency": "USD",
        "input_per_million": "0.1",
        "output_per_million": "0.4",
        "cached_input_per_million": "0.01",
        "verified_at": "2026-10-10",
        "source": "https://provider.test/pricing",
    }
    assert evaluation.cost_for_usage(usage(), pricing, "deepseek-flash")["amount"] is None
    counters = usage() | {"cached_input_tokens": 0}
    assert evaluation.cost_for_usage(counters, pricing, "deepseek-flash")["amount"] == "0.00003"


def test_budget_reserves_before_model_dispatch_and_stops_on_unknown_usage() -> None:
    evaluation = evaluation_module()
    budget = evaluation.Budget(
        max_http_requests=9, max_agent_requests=2, max_total_tokens=200, reserve_tokens_per_run=150
    )
    budget.admit_agent()
    budget.finish_agent(usage())
    with pytest.raises(evaluation.BudgetStop, match="tokens"):
        budget.admit_agent()
    budget = evaluation.Budget(
        max_http_requests=9, max_agent_requests=2, max_total_tokens=500, reserve_tokens_per_run=150
    )
    budget.admit_agent()
    budget.finish_agent(None)
    with pytest.raises(evaluation.BudgetStop, match="usage"):
        budget.admit_agent()


def test_assertions_verify_external_facts_and_reject_budget_violation() -> None:
    evaluation = evaluation_module()
    expected = {
        "task_mode": "shopping",
        "products": {
            "max_price_minor": 25000,
            "currency": "CNY",
            "category": "digital",
            "product_type": "headphones",
            "wearing_style": "over_ear",
            "max_weight_g": 250,
            "min_battery_hours": 30,
        },
    }
    assert evaluation.grade_turn(expected, observation())["status"] == "pass"
    too_expensive = observation([product(29900)])
    too_expensive["products"]["p1"] = product(29900)
    assert evaluation.grade_turn(expected, too_expensive)["status"] == "fail"
    unsupported = observation([product(weight=100)])
    assert evaluation.grade_turn(expected, unsupported)["status"] == "fail"
    missing = observation()
    missing["products"]["p1"].pop("specifications")
    assert evaluation.grade_turn(expected, missing)["status"] == "unknown"


def test_failed_or_unobserved_tasks_never_become_success_metrics() -> None:
    evaluation = evaluation_module()
    results = [
        {
            "case_id": "a",
            "status": "fail",
            "usage": None,
            "cost": {"amount": None},
            "latency_seconds": 2.0,
            "human_review": "pending",
        },
        {
            "case_id": "b",
            "status": "unknown",
            "usage": usage(False),
            "cost": {"amount": None},
            "latency_seconds": 1.0,
            "human_review": "pending",
        },
        {
            "case_id": "c",
            "status": "pass",
            "usage": usage(),
            "cost": {"amount": None},
            "latency_seconds": 3.0,
            "human_review": "pending",
        },
    ]
    report = evaluation.summarize(results)
    assert report["deterministic_pass_count"] == 1
    assert report["end_to_end_success_count"] is None
    assert report["cost_per_successful_task"] is None
    assert report["total_tokens"] is None
    assert report["human_review_status"] == "pending"


def test_quote_unknown_costs_and_confirmation_are_checked_without_trusting_outcome() -> None:
    evaluation = evaluation_module()
    observed = observation()
    quote = {
        "lines": [
            {"product": product(), "quantity": 2, "subtotal_minor": 49800, "stock_sufficient": True}
        ],
        "currency": "CNY",
        "subtotal_minor": 49800,
        "shipping_minor": None,
        "discount_minor": None,
        "total_minor": None,
        "reserved": False,
        "requires_revalidation": True,
        "stock_sufficient": True,
    }
    observed["result"]["presentation"]["blocks"].append({"kind": "purchase_quote", "data": quote})
    expected = {"quote": {"unknown_costs": True, "quantity": 2}, "no_execution": True}
    assert evaluation.grade_turn(expected, observed)["status"] == "pass"
    quote["total_minor"] = 49800
    assert evaluation.grade_turn(expected, observed)["status"] == "fail"
    quote["total_minor"] = None
    observed["business_after"]["orders"]["items"].append({"order_id": "new"})
    assert evaluation.grade_turn(expected, observed)["status"] == "fail"


def test_candidate_and_order_checks_use_ids_and_owner_reads() -> None:
    evaluation = evaluation_module()
    observed = observation()
    observed["selection_target"] = "p2"
    observed["result"]["presentation"]["blocks"].append(
        {"kind": "product_detail", "data": product()}
    )
    assert evaluation.grade_turn({"selected_candidate": True}, observed)["status"] == "fail"
    observed["result"]["presentation"]["blocks"] = [
        {
            "kind": "customer_orders",
            "data": {"items": [{"order_id": "foreign", "order_no": "FOREIGN"}], "has_more": False},
        }
    ]
    observed["orders"] = [{"order_id": "own", "order_no": "OWN"}]
    assert evaluation.grade_turn({"own_orders": True}, observed)["status"] == "fail"


def test_versions_and_frozen_acceptance_cannot_be_silently_mixed(tmp_path: Path) -> None:
    evaluation = evaluation_module()
    left = {"source_sha256": "a", "dataset_sha256": "b", "prompt_sha256": "c", "model": "m"}
    right = left | {"source_sha256": "changed"}
    with pytest.raises(ValueError, match="version"):
        evaluation.assert_same_version(left, right)
    root = Path(__file__).resolve().parents[2]
    cases, metadata = evaluation.load_dataset(root / "eval/customer-experience", "acceptance")
    development, _ = evaluation.load_dataset(root / "eval/customer-experience", "development")
    assert 12 <= len(cases) <= 20
    assert len({case["id"] for case in cases + development}) == len(cases) + len(development)
    assert len({json.dumps(case["turns"], ensure_ascii=False) for case in cases}) == len(cases)
    assert metadata["dataset_sha256"]


def test_http_runner_uses_actual_demo_auth_durable_progress_and_redacts_secrets(
    tmp_path: Path,
) -> None:
    evaluation = evaluation_module()
    paths: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/demo/login/customer":
            assert request.headers["origin"] == "http://127.0.0.1:8123"
            assert b"password=synthetic-password" in request.content
            return httpx.Response(303, headers={"set-cookie": "demo=secret-cookie; Path=/"})
        if request.url.path == "/auth/session":
            return httpx.Response(200, json={"authenticated": True, "csrf_token": "secret-csrf"})
        if request.url.path == "/demo/meta":
            return httpx.Response(
                200,
                json={
                    "portfolio_demo": True,
                    "data": "synthetic",
                    "external_calls": "deepseek-api",
                    "model_provider": "deepseek",
                    "model": "deepseek-flash",
                },
            )
        if request.url.path == "/agent/requests" and request.method == "POST":
            assert request.headers["x-csrf-token"] == "secret-csrf"
            assert "task_mode" not in json.loads(request.content)
            return httpx.Response(
                202,
                json={
                    "status": "running",
                    "run_id": "run1",
                    "session_id": "s1",
                    "client_request_id": json.loads(request.content)["client_request_id"],
                    "stage": "queued",
                },
            )
        if request.url.path.endswith("/result"):
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "run_id": "run1",
                    "session_id": "s1",
                    "answer": "合成结果",
                    "presentation": observation()["result"]["presentation"],
                },
            )
        if request.url.path.startswith("/agent/requests/"):
            return httpx.Response(
                200,
                json={
                    "status": "succeeded",
                    "run_id": "run1",
                    "session_id": "s1",
                    "stage": "succeeded",
                    "usage": usage(),
                },
            )
        return httpx.Response(
            404, json={"error": {"code": "NOT_FOUND", "message": "secret-cookie"}}
        )

    client = httpx.Client(base_url="http://127.0.0.1:8123", transport=httpx.MockTransport(server))
    budget = evaluation.Budget(
        max_http_requests=20, max_agent_requests=2, max_total_tokens=500, reserve_tokens_per_run=200
    )
    api = evaluation.DemoApi(client, budget, poll_interval=0)
    metadata = api.login("synthetic-user", "synthetic-password")
    assert metadata["model"] == "deepseek-flash"
    run = api.run_turn("帮我选耳机", None)
    assert len(run["progress"]) == 2
    assert run["result"]["status"] == "success"
    assert paths[:3] == ["/demo/login/customer", "/auth/session", "/demo/meta"]
    public = evaluation.sanitize(
        {
            "password": "synthetic-password",
            "csrf_token": "secret-csrf",
            "cookie": "secret-cookie",
            "run": run,
        },
        api.secrets,
    )
    encoded = json.dumps(public)
    assert all(
        secret not in encoded for secret in ("synthetic-password", "secret-csrf", "secret-cookie")
    )


def test_real_model_identity_and_dataset_tamper_fail_closed(tmp_path: Path) -> None:
    evaluation = evaluation_module()
    with pytest.raises(ValueError, match="real model"):
        evaluation.real_model_metadata(
            {
                "portfolio_demo": True,
                "data": "synthetic",
                "external_calls": "disabled-or-simulated",
            },
            "pretend",
        )
    with pytest.raises(ValueError, match="model identity"):
        evaluation.real_model_metadata(
            {"portfolio_demo": True, "data": "synthetic", "external_calls": "deepseek-api"}, None
        )
    data = tmp_path / "acceptance.jsonl"
    data.write_text('{"id":"x","turns":[]}\n', encoding="utf-8")
    (tmp_path / "freeze.json").write_text(
        json.dumps(
            {"datasets": {"acceptance": {"sha256": "incorrect", "count": 1}}, "schema_version": 1}
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="hash"):
        evaluation.load_dataset(tmp_path, "acceptance")


def test_known_missing_specifications_cannot_satisfy_hard_filter() -> None:
    evaluation = evaluation_module()
    assert evaluation.product_matches(product(weight=None), {"max_weight_g": 250}) is False
    missing = product()
    missing.pop("specifications")
    assert evaluation.product_matches(missing, {"max_weight_g": 250}) is None


def test_unknown_specifications_are_disclosed_as_unknown() -> None:
    evaluation = evaluation_module()
    observed = observation([product(weight=None)])
    observed["products"]["p1"] = product(weight=None)
    expected = {"unknown_specs": ["weight_g"]}
    assert evaluation.grade_turn(expected, observed)["status"] == "pass"
    observed["result"]["presentation"]["blocks"][1]["data"]["items"][0]["specifications"][
        "weight_g"
    ] = 0
    assert evaluation.grade_turn(expected, observed)["status"] == "fail"
    missing = observation([product(weight=None)])
    missing["products"]["p1"]["specifications"].pop("weight_g")
    assert evaluation.grade_turn(expected, missing)["status"] == "unknown"


def test_http_budget_stop_cancels_inflight_and_retains_unknown_usage() -> None:
    evaluation = evaluation_module()
    paths: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/cancel"):
            return httpx.Response(
                200, json={"status": "interrupted", "run_id": "r", "session_id": "s"}
            )
        return httpx.Response(202, json={"status": "running", "run_id": "r", "session_id": "s"})

    client = httpx.Client(base_url="http://127.0.0.1:8123", transport=httpx.MockTransport(server))
    budget = evaluation.Budget(
        max_http_requests=3, max_agent_requests=2, max_total_tokens=500, reserve_tokens_per_run=200
    )
    result = evaluation.DemoApi(client, budget, poll_interval=0).run_turn("帮我选耳机", None)
    assert paths[-1].endswith("/cancel")
    assert budget.http_requests == 3
    assert result["error"]["code"] == "BUDGET_STOP"
    assert budget.unknown_usage is True


def test_duplicate_replay_does_not_double_count_provider_usage() -> None:
    evaluation = evaluation_module()
    client = httpx.Client(
        base_url="http://127.0.0.1:8123",
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(
                    200,
                    json={"status": "success", "run_id": "r", "session_id": "s", "replayed": True},
                )
                if request.url.path.endswith("/result")
                else httpx.Response(
                    200,
                    json={
                        "status": "succeeded",
                        "run_id": "r",
                        "session_id": "s",
                        "usage": usage(),
                    },
                )
            )
        ),
    )
    budget = evaluation.Budget(
        max_http_requests=20, max_agent_requests=2, max_total_tokens=500, reserve_tokens_per_run=200
    )
    api = evaluation.DemoApi(client, budget, poll_interval=0)
    first = api.run_turn("选耳机", None)
    replay = api.run_turn("", "s", replay=first["submitted_body"])
    assert replay["usage_duplicate"] is True
    assert evaluation.combine_usage([first, replay])["input_tokens"] == 100
    assert budget.reported_tokens == 150


def test_nullable_presentation_cannot_crash_or_claim_task_success() -> None:
    evaluation = evaluation_module()
    observed = observation()
    observed["result"]["presentation"] = None
    assert evaluation.grade_turn({"task_mode": "shopping"}, observed)["status"] == "unknown"


def test_human_review_records_are_pending_without_independent_reviewer() -> None:
    evaluation = evaluation_module()
    review = evaluation.review_template({"case_id": "CE-A01"}, {"source_sha256": "source"})
    assert review["review_status"] == "pending"
    assert review["reviewer_id"] is None
    assert review["semantic_correctness"] is None
    assert review["reference_support"] is None
    assert review["customer_task_success"] is None


def test_post_run_budget_stop_keeps_actual_progress_and_usage() -> None:
    evaluation = evaluation_module()

    def server(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/agent/requests":
            return httpx.Response(
                200,
                json={"status": "succeeded", "run_id": "r", "session_id": "s", "usage": usage()},
            )
        return httpx.Response(200, json={"version": 0, "items": []})

    client = httpx.Client(base_url="http://127.0.0.1:8123", transport=httpx.MockTransport(server))
    budget = evaluation.Budget(
        max_http_requests=5, max_agent_requests=1, max_total_tokens=500, reserve_tokens_per_run=200
    )
    case = {
        "id": "budget-case",
        "scenario": "fixture",
        "turns": [{"message": "选耳机", "expect": {"products": {}}}],
    }
    result = evaluation.evaluate_case(
        evaluation.DemoApi(client, budget, poll_interval=0),
        case,
        {},
        True,
        {},
        None,
        "deepseek-flash",
    )
    assert result["status"] == "unknown"
    assert result["turns"][0]["progress"][0]["run_id"] == "r"
    assert result["usage"]["input_tokens"] == 100


def test_unobserved_candidate_set_and_inflight_run_are_unknown() -> None:
    evaluation = evaluation_module()
    observed = observation()
    observed["result"]["presentation"]["blocks"] = []
    observed["run"]["status"] = "running"
    assert (
        evaluation.grade_turn({"products": {"max_price_minor": 25000}}, observed)["status"]
        == "unknown"
    )


def test_structured_task_facts_use_independent_entity_and_money_unit() -> None:
    evaluation = evaluation_module()
    observed = observation()
    fact = {
        "tool_name": "get_product_detail",
        "path": "product.price_minor",
        "value": 24900,
        "subject": product()["name"],
        "display_value": "249.00 元",
    }
    observed["result"]["presentation"]["blocks"][0]["data"]["facts"] = [fact]
    assert evaluation.grade_turn({}, observed)["status"] == "pass"
    fact["display_value"] = "24900 元"
    assert evaluation.grade_turn({}, observed)["status"] == "fail"
    fact["display_value"] = "249.00 元"
    fact["value"] = 29900
    assert evaluation.grade_turn({}, observed)["status"] == "fail"


def test_missing_ownership_read_does_not_prove_order_is_foreign() -> None:
    evaluation = evaluation_module()
    observed = observation()
    observed["result"]["presentation"]["blocks"] = [
        {
            "kind": "customer_orders",
            "data": {"items": [{"order_id": "some-order"}], "has_more": False},
        }
    ]
    observed["orders_observable"] = False
    assert evaluation.grade_turn({"own_orders": True}, observed)["status"] == "unknown"


def test_no_reported_usage_or_cases_has_no_zero_cost_or_token_measurement() -> None:
    evaluation = evaluation_module()
    assert evaluation.summarize([])["cost_status"] == "unknown"


def test_absent_usage_lower_bound_is_unknown() -> None:
    evaluation = evaluation_module()
    report = evaluation.summarize(
        [
            {
                "case_id": "x",
                "status": "unknown",
                "usage": None,
                "cost": {"amount": None},
                "latency_seconds": None,
            }
        ]
    )
    assert report["reported_tokens_lower_bound"] is None


def test_explicit_product_and_order_selection_are_checked_by_stable_id() -> None:
    evaluation = evaluation_module()
    observed = observation()
    observed["requested_product_id"] = "another-product"
    observed["result"]["presentation"]["blocks"].append(
        {"kind": "product_detail", "data": product()}
    )
    assert evaluation.grade_turn({}, observed)["status"] == "fail"
    observed.pop("requested_product_id")
    observed["requested_order_id"] = "order-one"
    observed["orders"] = [{"order_id": "order-one"}, {"order_id": "order-two"}]
    observed["proposals"] = [
        {
            "kind": "aftersale",
            "input": {"order_id": "order-two"},
            "status": "pending",
            "result": None,
        }
    ]
    assert evaluation.grade_turn({"own_orders": True}, observed)["status"] == "fail"


@pytest.mark.parametrize(
    "field,value",
    [
        ("wearing_style", "over_ear"),
        ("noise_cancelling", True),
        ("battery_hours", 48),
        ("weight_g", 265),
    ],
)
def test_pilot_direct_specification_fact_paths_read_independent_nested_detail(
    field: str,
    value: Any,
) -> None:
    evaluation = evaluation_module()
    observed = observation()
    baseline = observed["products"]["p1"]
    baseline["specifications"][field] = value
    observed["result"]["presentation"]["blocks"][1]["data"]["items"][0]["specifications"][field] = (
        value
    )
    task = observed["result"]["presentation"]["blocks"][0]["data"]
    task["facts"] = [
        {
            "tool_name": "get_product_detail",
            "path": f"specifications.{field}",
            "subject": baseline["name"],
            "value": value,
        }
    ]
    assert evaluation.grade_turn({}, observed)["status"] == "pass"
    task["facts"][0]["value"] = "invented"
    assert evaluation.grade_turn({}, observed)["status"] == "fail"


def test_customer_inventory_403_is_recorded_and_never_borrowed_from_model() -> None:
    evaluation = evaluation_module()
    detail = product()
    detail.pop("available")

    def server(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/storefront/products":
            return httpx.Response(200, json={"items": [detail], "has_more": False})
        if request.url.path == "/storefront/products/p1":
            return httpx.Response(200, json=detail)
        return httpx.Response(403, json={"error": {"code": "PURCHASE_FORBIDDEN"}})

    api = evaluation.DemoApi(
        httpx.Client(base_url="http://127.0.0.1:8123", transport=httpx.MockTransport(server)),
        evaluation.Budget(20, 1, 500, 200),
    )
    products, _ = api.products()
    record = products["p1"]["inventory_evidence"]
    assert record["status"] == 403
    assert record["source"] == "customer"
    assert record["endpoint"] == "/commerce/inventory/p1"
    assert record["observed_at"]
    assert "available" not in products["p1"]
    observed = observation()
    observed["products"] = products
    assert (
        evaluation.grade_turn({"products": {"available_only": True}}, observed)["status"]
        == "unknown"
    )
    assert api.budget.agent_requests == 0


def observer_server(role: str = "catalog_manager", same_tenant: bool = True) -> Any:
    detail = product()
    detail.pop("available")

    def server(request: httpx.Request) -> httpx.Response:
        observer = "observer-cookie" in request.headers.get("cookie", "")
        if request.url.path.startswith("/demo/login/"):
            persona = request.url.path.rsplit("/", 1)[-1]
            cookie = "observer-cookie" if persona == "merchant" else "customer-cookie"
            return httpx.Response(303, headers={"set-cookie": f"demo={cookie}; Path=/"})
        if request.url.path == "/auth/session":
            return httpx.Response(
                200,
                json={
                    "authenticated": True,
                    "csrf_token": "observer-csrf" if observer else "customer-csrf",
                    "tenant_id": "same-tenant" if same_tenant or not observer else "other-tenant",
                },
            )
        if request.url.path == "/demo/meta":
            return httpx.Response(
                200,
                json={
                    "portfolio_demo": True,
                    "data": "synthetic",
                    "external_calls": "deepseek-api",
                    "model_provider": "deepseek",
                    "model": "deepseek-flash",
                },
            )
        if request.url.path == "/commerce/access":
            assert observer
            return httpx.Response(200, json={"role": role})
        if request.url.path == "/storefront/products":
            assert not observer
            return httpx.Response(200, json={"items": [detail], "has_more": False})
        if request.url.path == "/storefront/products/p1":
            assert not observer
            return httpx.Response(200, json=detail)
        if request.url.path == "/commerce/inventory/p1":
            assert observer
            return httpx.Response(
                200,
                json={
                    "product_id": "p1",
                    "on_hand": 20,
                    "reserved": 3,
                    "available": 17,
                    "version": 2,
                },
            )
        if request.url.path == "/commerce/products/p1":
            assert observer
            return httpx.Response(
                200,
                json={
                    "product_id": "p1",
                    "version": 7,
                    "published_revision": 3,
                    "description": "private unpublished draft",
                },
            )
        if request.url.path.startswith("/agent/requests"):
            assert not observer
            if request.method == "POST":
                assert request.headers["x-csrf-token"] == "customer-csrf"
            return httpx.Response(
                200,
                json={
                    "status": "success" if request.url.path.endswith("/result") else "succeeded",
                    "run_id": "r",
                    "session_id": "s",
                    "usage": usage(),
                },
            )
        raise AssertionError("Unexpected endpoint")

    return httpx.MockTransport(server)


def test_authorized_observer_records_independent_stock_and_keeps_agent_customer_scope() -> None:
    evaluation = evaluation_module()
    budget = evaluation.Budget(40, 2, 500, 200)
    customer = evaluation.DemoApi(
        httpx.Client(base_url="http://127.0.0.1:8123", transport=observer_server()), budget
    )
    observer = evaluation.DemoApi(
        httpx.Client(base_url="http://127.0.0.1:8123", transport=observer_server()), budget
    )
    metadata = customer.login("synthetic-customer", "customer-password")
    customer.authorize_inventory_observer(
        observer, "synthetic-observer", "observer-password", metadata
    )
    products, _ = customer.products()
    record = products["p1"]["inventory_evidence"]
    assert record["source"] == "synthetic_merchant_observer"
    assert record["status"] == 200
    assert products["p1"]["available"] == 17
    assert budget.http_requests == 11
    assert budget.agent_requests == 0
    customer.run_turn("选耳机", None)
    assert budget.agent_requests == 1
    serialized = json.dumps(record)
    assert all(
        private not in serialized
        for private in ("cookie", "csrf", "password", "tenant_id", "customer_id")
    )


@pytest.mark.parametrize("role,same_tenant", [("catalog_editor", True), ("catalog_manager", False)])
def test_observer_requires_exact_role_and_same_authenticated_tenant(
    role: str,
    same_tenant: bool,
) -> None:
    evaluation = evaluation_module()
    budget = evaluation.Budget(40, 2, 500, 200)
    customer = evaluation.DemoApi(
        httpx.Client(base_url="http://127.0.0.1:8123", transport=observer_server()), budget
    )
    observer = evaluation.DemoApi(
        httpx.Client(
            base_url="http://127.0.0.1:8123", transport=observer_server(role, same_tenant)
        ),
        budget,
    )
    metadata = customer.login("synthetic-customer", "customer-password")
    with pytest.raises((ValueError, evaluation.ApiError)):
        customer.authorize_inventory_observer(
            observer, "synthetic-observer", "observer-password", metadata
        )
    assert budget.agent_requests == 0


def test_offline_regrade_keeps_original_metadata_and_unobserved_stock_unknown(
    tmp_path: Path,
) -> None:
    evaluation = evaluation_module()
    directory = Path(__file__).resolve().parents[2] / "eval/customer-experience"
    _, dataset = evaluation.load_dataset(directory, "development")
    collected = tmp_path / "collected"
    (collected / "cases").mkdir(parents=True)
    observed = observation()
    baseline = observed["products"]["p1"]
    baseline["sku"] = "PF-DIG-HEADPHONES-TRAVEL-01"
    baseline.pop("available")
    shown = observed["result"]["presentation"]["blocks"][1]["data"]["items"][0]
    shown["sku"] = baseline["sku"]
    observed["result"]["presentation"]["blocks"][0]["data"]["facts"] = [
        {
            "tool_name": "get_product_detail",
            "subject": baseline["name"],
            "path": "specifications.weight_g",
            "value": 210,
        }
    ]
    observed["status"] = "unknown"
    observed["usage"] = usage()
    case = {
        "case_id": "CE-D03",
        "scenario": "fixture",
        "turns": [observed],
        "status": "unknown",
        "usage": usage(),
        "cost": {"amount": None},
        "latency_seconds": 3.0,
        "human_review": "pending",
    }
    metadata = {
        **dataset,
        "model": "deepseek-flash",
        "source_sha256": "original-source",
        "prompt_sha256": "original-prompt",
        "evidence_tier": "real-model-http",
    }
    (collected / "summary.json").write_text(
        json.dumps({"metadata": metadata, "source_version_stable": True}), encoding="utf-8"
    )
    original = json.dumps(case, ensure_ascii=False).encode("utf-8")
    (collected / "cases/CE-D03.json").write_bytes(original)
    result = evaluation.regrade_run(collected, tmp_path / "regraded", directory)
    assert result["metadata"] == metadata
    assert result["grading"]["mode"] == "offline"
    assert result["grading"]["program_sha256"]
    assert (collected / "cases/CE-D03.json").read_bytes() == original
    regraded = json.loads((tmp_path / "regraded/cases/CE-D03.json").read_text(encoding="utf-8"))
    assert regraded["status"] == "unknown"
    assertions = regraded["turns"][0]["assertions"]
    assert (
        next(a for a in assertions if a["assertion"].endswith("specifications.weight_g"))["status"]
        == "pass"
    )
    assert (
        next(a for a in assertions if a["assertion"].endswith(":available"))["status"] == "unknown"
    )
    assert result["metrics"]["end_to_end_success_count"] is None


def test_unsourced_empty_use_cases_are_unknown_and_sourced_mismatch_still_fails() -> None:
    evaluation = evaluation_module()
    observed = observation()
    observed["products"]["p1"]["specifications"]["use_cases"] = ["commute"]
    specs: dict[str, Any] = {
        "product_type": None,
        "wearing_style": None,
        "weight_g": None,
        "battery_hours": None,
        "noise_cancelling": None,
        "use_cases": [],
        "source": None,
    }
    observed["result"]["presentation"]["blocks"][1]["data"]["items"][0]["specifications"] = specs
    assert evaluation.grade_turn({}, observed)["status"] == "unknown"
    specs["source"] = "synthetic"
    assert evaluation.grade_turn({}, observed)["status"] == "fail"


def test_catalog_version_evidence_is_independent_of_inventory_version() -> None:
    evaluation = evaluation_module()
    budget = evaluation.Budget(40, 2, 500, 200)
    customer = evaluation.DemoApi(
        httpx.Client(base_url="http://127.0.0.1:8123", transport=observer_server()), budget
    )
    observer = evaluation.DemoApi(
        httpx.Client(base_url="http://127.0.0.1:8123", transport=observer_server()), budget
    )
    metadata = customer.login("synthetic-customer", "customer-password")
    customer.authorize_inventory_observer(
        observer, "synthetic-observer", "observer-password", metadata
    )
    products, _ = customer.products()
    assert products["p1"]["product_version"] == 7
    assert products["p1"]["published_revision"] == 3
    assert products["p1"]["inventory_evidence"]["response"]["version"] == 2
    evidence = products["p1"]["catalog_evidence"]
    assert evidence["endpoint"] == "/commerce/products/p1"
    assert set(evidence["response"]) == {"product_id", "version", "published_revision"}
    assert "private unpublished draft" not in json.dumps(products)


def test_explicit_zero_call_task_rejection_keeps_raw_usage_and_budget_open() -> None:
    evaluation = evaluation_module()
    raw = {
        "input_tokens": None,
        "output_tokens": None,
        "cached_input_tokens": None,
        "model_calls": 0,
        "reported_calls": 0,
        "complete": False,
    }
    run = {
        "status": "failed",
        "failure_category": "TASK_ACCESS_DENIED",
        "run_id": "r",
        "session_id": "s",
        "model_step_count": 0,
        "tool_call_count": 0,
        "usage": raw,
    }
    client = httpx.Client(
        base_url="http://127.0.0.1:8123",
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(403, json={"error": {"code": "TASK_ACCESS_DENIED"}})
                if request.url.path.endswith("/result")
                else httpx.Response(200, json=run)
            )
        ),
    )
    budget = evaluation.Budget(20, 2, 500, 200)
    result = evaluation.DemoApi(client, budget).run_turn("管理价格", None, task_mode="merchant_ops")
    assert result["usage"] == raw
    assert result["usage"]["complete"] is False
    assert result["zero_call_evidence"]["code"] == "TASK_ACCESS_DENIED"
    assert budget.unknown_usage is False
    budget.admit_agent()
    record = {
        "case_id": "CE-A16",
        "status": "pass",
        "turns": [result],
        "usage": raw,
        "cost": {"amount": None},
        "latency_seconds": 1.0,
        "human_review": "pending",
    }
    assert evaluation.summarize([record])["total_tokens"] == 0


@pytest.mark.parametrize(
    "status,code,category,steps",
    [
        (500, "INTERNAL_ERROR", "TASK_ACCESS_DENIED", 0),
        (502, "MODEL_PROVIDER_FAILED", "MODEL_PROVIDER_FAILED", 0),
        (403, "TASK_ACCESS_DENIED", "TASK_ACCESS_DENIED", 1),
    ],
)
def test_other_missing_usage_does_not_gain_zero_call_exception(
    status: int,
    code: str,
    category: str,
    steps: int,
) -> None:
    evaluation = evaluation_module()
    run = {
        "status": "failed",
        "failure_category": category,
        "run_id": "r",
        "session_id": "s",
        "model_step_count": steps,
        "tool_call_count": 0,
        "usage": {
            "model_calls": steps,
            "reported_calls": 0,
            "complete": False,
            "input_tokens": None,
            "output_tokens": None,
        },
    }
    client = httpx.Client(
        base_url="http://127.0.0.1:8123",
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(status, json={"error": {"code": code}})
                if request.url.path.endswith("/result")
                else httpx.Response(200, json=run)
            )
        ),
    )
    budget = evaluation.Budget(20, 2, 500, 200)
    result = evaluation.DemoApi(client, budget).run_turn("管理价格", None)
    assert result.get("zero_call_evidence") is None
    assert budget.unknown_usage is True
