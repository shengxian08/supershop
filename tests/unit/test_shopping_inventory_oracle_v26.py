"""An inventory fact needs independent authenticated counters, never model prose."""

from copy import deepcopy
from typing import Any

import pytest

from tests.unit.test_shopping_dialogue_evaluation import module


class CatalogApi:
    def __init__(self, observer: bool = True) -> None:
        self.inventory_observer = object() if observer else None
        self.calls: list[str] = []
        self.product: dict[str, Any] = {
            "product_id": "a", "name": "Product a", "price_minor": 100,
            "available": 8, "inventory_evidence": {
                "endpoint": "/commerce/inventory/a", "status": 200,
                "source": "synthetic_merchant_observer", "counters_verified": True,
                "response": {"product_id": "a", "on_hand": 10, "reserved": 2,
                             "available": 8, "version": 4},
            },
        }

    def request(self, method: str, path: str) -> dict[str, Any]:
        assert method == "GET"
        self.calls.append(path)
        if path.startswith("/storefront/products?"):
            return {"items": [{"product_id": "a"}], "has_more": False}
        return {k: v for k, v in self.product.items()
                if k not in {"available", "inventory_evidence"}}

    def public_product(self, product_id: str) -> dict[str, Any]:
        assert product_id == "a"
        self.calls.append("public_product:a")
        return deepcopy(self.product)


def test_configured_observer_supplies_inventory_to_the_independent_fact_oracle() -> None:
    evaluation = module()
    api = CatalogApi()
    products = evaluation.read_public_catalog(api, require_inventory=True)
    assert products["a"]["available"] == 8
    fact = {"tool_name": "search_products_filtered", "subject": "a", "path": "items.5.available"}
    assert evaluation._independently_read_shopping_fact(fact, products)[:2] == (True, 8)
    assert evaluation.inventory_signature(products) == {"a": (10, 2, 8, 4)}


def test_mandatory_inventory_observer_fails_before_any_agent_run_when_not_configured() -> None:
    with pytest.raises(ValueError, match="observer"):
        module().read_public_catalog(CatalogApi(False), require_inventory=True)


@pytest.mark.parametrize("field,value", [
    ("available", 9), ("reserved", -1), ("on_hand", "10"),
    ("product_id", "another"), ("version", None),
])
def test_inconsistent_or_missing_independent_counters_cannot_certify_stock(
    field: str, value: Any,
) -> None:
    api = CatalogApi()
    api.product["inventory_evidence"]["response"][field] = value
    with pytest.raises(ValueError):
        module().read_public_catalog(api, require_inventory=True)


@pytest.mark.parametrize("field,value", [("status", 403), ("endpoint", "/wrong"),
                                        ("counters_verified", False)])
def test_failed_or_wrong_endpoint_is_not_independent_inventory_evidence(
    field: str, value: Any,
) -> None:
    api = CatalogApi()
    api.product["inventory_evidence"][field] = value
    with pytest.raises(ValueError):
        module().read_public_catalog(api, require_inventory=True)


def test_legacy_optional_catalogue_does_not_claim_an_inventory_oracle() -> None:
    evaluation = module()
    products = evaluation.read_public_catalog(CatalogApi(False))
    assert "available" not in products["a"]
    with pytest.raises(ValueError):
        evaluation.inventory_signature(products)


def test_http_budget_reserves_cancellation_and_both_authenticated_logouts() -> None:
    evaluation = module()
    budget = evaluation.ReplayBudget(9, 1, 1000, 100, cleanup_reserve=3)
    for _ in range(6):
        budget.http()
    with pytest.raises(evaluation.BudgetStop):
        budget.http()
    for _ in range(3):
        budget.http(cleanup=True)
    assert budget.http_requests == 9 and budget.max_http_requests == 9
    with pytest.raises(evaluation.BudgetStop):
        budget.http(cleanup=True)


def test_missing_observer_environment_is_rejected_as_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evaluation = module()
    monkeypatch.delenv("SHOPPING_TEST_OBSERVER_USER", raising=False)
    monkeypatch.setenv("SHOPPING_TEST_OBSERVER_PASSWORD", "synthetic-secret")
    with pytest.raises(ValueError, match="credentials") as error:
        evaluation.observer_credentials("SHOPPING_TEST_OBSERVER_USER",
                                        "SHOPPING_TEST_OBSERVER_PASSWORD")
    assert "synthetic-secret" not in str(error.value)
