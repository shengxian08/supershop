import importlib
from datetime import UTC, datetime
from types import ModuleType
from uuid import uuid4

import pytest
from pydantic import ValidationError


def shopping() -> ModuleType:
    return importlib.import_module("ecommerce_agent.commerce.shopping")


def test_filtered_price_requires_currency_and_rejects_authority_parameters() -> None:
    m = shopping()
    with pytest.raises(ValidationError):
        m.ProductFilter(min_price_minor=1)
    with pytest.raises(ValidationError):
        m.ProductFilter(tenant_id=str(uuid4()))
    with pytest.raises(ValidationError):
        m.ProductFilter(min_price_minor=5, max_price_minor=1, currency="CNY")


def test_quote_uses_integer_money_and_merged_quantities_without_inventing_shipping() -> None:
    m = shopping()
    product = uuid4()
    fact = m.ProductFact(
        product_id=product,
        sku="P1",
        name="样品",
        description="事实",
        category="home",
        price_minor=199,
        currency="CNY",
        available=4,
        product_version=2,
        published_revision=1,
        observed_at=datetime.now(UTC),
    )
    input = m.PurchasePlan(
        lines=[{"product_id": product, "quantity": 1}, {"product_id": product, "quantity": 2}],
        currency="CNY",
    )
    quote = m.calculate_quote(input, [fact])
    assert quote.subtotal_minor == 597 and quote.stock_sufficient
    assert len(quote.lines) == 1 and quote.lines[0].quantity == 3
    assert quote.shipping_minor is None and quote.discount_minor is None
    assert quote.total_minor is None
    assert (
        m.calculate_quote(
            m.PurchasePlan(lines=[{"product_id": product, "quantity": 5}], currency="CNY"), [fact]
        ).stock_sufficient
        is False
    )
    with pytest.raises(ValueError):
        m.calculate_quote(
            m.PurchasePlan(lines=[{"product_id": product, "quantity": 1}], currency="USD"), [fact]
        )


def test_old_product_fact_has_unknown_specifications() -> None:
    m = shopping()
    fact = m.ProductFact(
        product_id=uuid4(),
        sku="OLD",
        name="旧商品",
        description="没有发布规格",
        category="digital",
        price_minor=29_900,
        currency="CNY",
        available=1,
        product_version=1,
        published_revision=1,
        observed_at=datetime.now(UTC),
    )
    assert "specifications" in m.ProductFact.model_fields
    specs = fact.specifications
    assert specs.product_type is None and specs.wearing_style is None
    assert specs.weight_g is None and specs.battery_hours is None
    assert specs.noise_cancelling is None and specs.source is None
    assert specs.use_cases == ()


def test_published_specifications_round_trip_with_explicit_demo_source() -> None:
    m = shopping()
    assert hasattr(m, "ProductSpecifications")
    data = {
        "product_type": "headphones",
        "wearing_style": "over_ear",
        "weight_g": 210,
        "battery_hours": 32,
        "noise_cancelling": False,
        "use_cases": ["commute", "office"],
        "source": "synthetic demo specifications",
    }
    specs = m.ProductSpecifications.model_validate(data)
    assert specs.model_dump(mode="json") == {**data, "material": None, "dimensions": None}


@pytest.mark.parametrize("claims", [
    {"product_type": "headphones"}, {"wearing_style": "over_ear"}, {"weight_g": 210},
    {"battery_hours": 0}, {"noise_cancelling": False}, {"use_cases": ["commute"]},
])
def test_meaningful_specifications_require_provenance(claims: dict[str, object]) -> None:
    m = shopping()
    with pytest.raises(ValidationError, match="source"):
        m.ProductSpecifications.model_validate(claims)


@pytest.mark.parametrize("source", [None, "", " ", "\t", 123])
def test_legacy_unsourced_specifications_read_as_unknown(source: object) -> None:
    m = shopping()
    assert hasattr(m, "read_published_specifications")
    specs = m.read_published_specifications({"weight_g": 210, "source": source})
    assert specs.weight_g is None and specs.source is None


@pytest.mark.parametrize(
    "data",
    [
        {"product_type": "manufacturer-claim"},
        {"wearing_style": "unknown"},
        {"weight_g": 0},
        {"weight_g": 100_001},
        {"weight_g": True},
        {"weight_g": "200"},
        {"battery_hours": -1},
        {"battery_hours": 1001},
        {"battery_hours": 1.5},
        {"noise_cancelling": "true"},
        {"use_cases": ["commute", "commute"]},
        {"use_cases": ["unpublished-use-case"]},
        {"use_cases": ["commute"] * 7},
        {"source": " "},
        {"source": "x" * 201},
        {"manufacturer": "unsupported"},
    ],
)
def test_specifications_reject_unbounded_or_untyped_claims(data: dict[str, object]) -> None:
    m = shopping()
    assert hasattr(m, "ProductSpecifications")
    with pytest.raises(ValidationError):
        m.ProductSpecifications.model_validate(data)


def test_product_filter_accepts_typed_hard_constraints_and_deterministic_sorting() -> None:
    m = shopping()
    criteria = m.ProductFilter(
        product_type="headphones",
        wearing_style="over_ear",
        max_weight_g=250,
        min_battery_hours=30,
        noise_cancelling=False,
        use_case="commute",
        exclude_terms=["入耳", "游戏"],
        excluded_wearing_styles=["in_ear"],
        currency="CNY",
        max_price_minor=30_000,
        sort_by="weight_asc",
    )
    assert criteria.max_weight_g == 250
    assert criteria.noise_cancelling is False
    assert criteria.exclude_terms == ("入耳", "游戏")
    assert criteria.excluded_wearing_styles == ("in_ear",)
    assert m.ProductFilter().sort_by == "recommended"


@pytest.mark.parametrize(
    "criteria",
    [
        {"max_price_minor": 30_000},
        {"max_weight_g": 0},
        {"max_weight_g": "250"},
        {"min_battery_hours": -1},
        {"min_battery_hours": True},
        {"noise_cancelling": 1},
        {"wearing_style": "headband"},
        {"excluded_wearing_styles": ["headband"]},
        {"excluded_wearing_styles": ["in_ear", "in_ear"]},
        {"excluded_wearing_styles": ["in_ear"] * 4},
        {"use_case": "unknown"},
        {"exclude_terms": [" "]},
        {"exclude_terms": ["x" * 51]},
        {"exclude_terms": [str(i) for i in range(11)]},
        {"sort_by": "model_score"},
    ],
)
def test_filter_rejects_unbounded_hard_constraints(criteria: dict[str, object]) -> None:
    m = shopping()
    with pytest.raises(ValidationError):
        m.ProductFilter.model_validate(criteria)


@pytest.mark.asyncio
async def test_comparison_preserves_requested_ids_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ecommerce_agent.infrastructure.database.agent_shopping import AgentShoppingService
    from ecommerce_agent.security.actor import ActorContext

    m = shopping()
    first, second = uuid4(), uuid4()
    observed = datetime.now(UTC)
    facts = [
        m.ProductFact(
            product_id=id_,
            sku=sku,
            name="合成耳机",
            description="用于比较排序",
            category="digital",
            price_minor=29_900,
            currency="CNY",
            available=1,
            product_version=1,
            published_revision=1,
            observed_at=observed,
        )
        for id_, sku in [(first, "A"), (second, "Z")]
    ]
    # The database reader's default SKU order differs from the customer's order.
    async def read_current(
        self: AgentShoppingService, actor: ActorContext, *, ids: tuple[object, ...],
    ) -> object:
        return m.ProductFacts(items=tuple(facts), observed_at=observed)

    monkeypatch.setattr(AgentShoppingService, "_read", read_current)
    service = AgentShoppingService.__new__(AgentShoppingService)
    result = await service.compare(
        ActorContext(uuid4(), uuid4(), subject="comparison-fixture"),
        m.CompareProducts(product_ids=(second, first)),
    )
    assert [item.product_id for item in result.items] == [second, first]
