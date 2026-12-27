from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ecommerce_agent.commerce.shopping import CompareProducts, ProductFilter, ProductSpecifications
from ecommerce_agent.infrastructure.database.agent_shopping import AgentShoppingService
from ecommerce_agent.infrastructure.database.models import CustomerRow, ProductRow, TenantRow
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_storefront import (
    SqlAlchemyStorefrontRepository,
)
from ecommerce_agent.security.actor import ActorContext

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Fixture = tuple[
    AgentShoppingService, ActorContext, dict[str, UUID], SqlAlchemyStorefrontRepository
]
VALID: dict[str, Any] = {
    "source": "synthetic demo specifications",
    "product_type": "headphones",
    "wearing_style": "over_ear",
    "weight_g": 210,
    "battery_hours": 32,
    "noise_cancelling": False,
    "use_cases": ["commute"],
}


@pytest_asyncio.fixture
async def create_products(migrated_postgres_url: str) -> AsyncIterator[Any]:
    engine = create_async_engine(migrated_postgres_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def create(samples: dict[str, dict[str, Any]]) -> Fixture:
        tenant, customer = uuid4(), uuid4()
        ids = {name: uuid4() for name in samples}
        async with sessions.begin() as session:
            session.add(TenantRow(id=tenant))
            await session.flush()
            session.add(CustomerRow(tenant_id=tenant, id=customer))
            await session.flush()
            for name, specs in samples.items():
                session.add(
                    ProductRow(
                        tenant_id=tenant,
                        id=ids[name],
                        sku=name,
                        name=f"Robustness headphones {name}",
                        description=r"literal 100% a_b C:\demo",
                        category="digital",
                        price_minor=24900,
                        currency="CNY",
                        is_active=True,
                        version=1,
                        published_revision=1,
                        specifications=specs,
                    )
                )
            await session.flush()
            for identity in ids.values():
                session.add(
                    InventoryRow(
                        tenant_id=tenant, product_id=identity, on_hand=24, reserved=0, version=1
                    )
                )
        actor = ActorContext(tenant, customer, subject="specification-robustness-fixture")
        return AgentShoppingService(sessions), actor, ids, SqlAlchemyStorefrontRepository(sessions)

    try:
        yield create
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "invalid",
    [
        {"weight_g": "unknown"},
        {"weight_g": "200"},
        {"weight_g": -1},
        {"weight_g": 0},
        {"weight_g": 100001},
        {"weight_g": 10**30},
        {"weight_g": 210.0},
        {"weight_g": 1.5},
        {"weight_g": True},
        {"battery_hours": "32"},
        {"battery_hours": -1},
        {"battery_hours": 1001},
        {"battery_hours": 32.0},
        {"wearing_style": "unknown"},
        {"product_type": "unpublished"},
        {"noise_cancelling": "false"},
        {"use_cases": ["commute", "commute"]},
        {"use_cases": ["unpublished"]},
        {"unsupported_extra": "value"},
    ],
)
async def test_malformed_json_never_breaks_public_page_compare_or_detail(
    create_products: Any,
    invalid: dict[str, Any],
) -> None:
    service, actor, ids, storefront = await create_products(
        {"A-invalid": VALID | invalid, "B-valid": VALID}
    )
    page = await service.search(actor, ProductFilter())
    assert [item.product_id for item in page.items] == [ids["A-invalid"], ids["B-valid"]]
    assert page.items[0].specifications == ProductSpecifications()
    assert page.items[1].specifications.weight_g == 210
    detail = await storefront.get_product(actor.tenant_id, ids["A-invalid"])
    assert detail is not None and detail.specifications == ProductSpecifications()
    comparison = await service.compare(
        actor, CompareProducts(product_ids=(ids["B-valid"], ids["A-invalid"]))
    )
    assert comparison.items[1].specifications == ProductSpecifications()


@pytest.mark.parametrize(
    "source", ["\u00a0", "demo\u200b", "demo\u202e", "demo\ue000", "demo\u0378"]
)
async def test_invalid_unicode_source_cannot_match_any_hard_condition_or_lead_sort(
    create_products: Any,
    source: str,
) -> None:
    service, actor, ids, _ = await create_products(
        {
            "A-source-invalid": VALID | {"source": source, "weight_g": 1, "battery_hours": 100},
            "B-valid": VALID,
        }
    )
    for criteria in (
        {"max_weight_g": 250},
        {"min_battery_hours": 0},
        {"product_type": "headphones"},
        {"wearing_style": "over_ear"},
        {"excluded_wearing_styles": ["in_ear"]},
        {"noise_cancelling": False},
        {"use_case": "commute"},
    ):
        page = await service.search(actor, ProductFilter.model_validate(criteria | {"limit": 1}))
        assert [item.product_id for item in page.items] == [ids["B-valid"]]
        assert page.has_more is False
    for sort in ("weight_asc", "battery_desc"):
        page = await service.search(actor, ProductFilter.model_validate({"sort_by": sort}))
        assert [item.product_id for item in page.items] == [ids["B-valid"], ids["A-source-invalid"]]


async def test_invalid_rows_are_filtered_before_limit_and_has_more(
    create_products: Any,
) -> None:
    samples = {
        f"A-invalid-{index:02}": VALID | {"source": "\u00a0", "weight_g": 1} for index in range(30)
    }
    samples |= {"Y-valid": VALID, "Z-valid": VALID | {"weight_g": 220}}
    service, actor, ids, _ = await create_products(samples)
    page = await service.search(actor, ProductFilter(max_weight_g=250, limit=1))
    assert [item.product_id for item in page.items] == [ids["Y-valid"]]
    assert page.has_more is True
    only_one = await service.search(actor, ProductFilter(max_weight_g=210, limit=1))
    assert [item.product_id for item in only_one.items] == [ids["Y-valid"]]
    assert only_one.has_more is False


@pytest.mark.parametrize("sort_by", ["weight_asc", "battery_desc"])
async def test_specification_sort_validates_all_fields_and_ranks_unknowns_last(
    create_products: Any,
    sort_by: str,
) -> None:
    service, actor, ids, _ = await create_products(
        {
            "A-bad-string": VALID | {"weight_g": "unknown"},
            "B-bad-extra": VALID | {"weight_g": 1, "battery_hours": 100, "extra": "unsupported"},
            "C-unknown": {},
            "Y-tie": VALID,
            "Z-tie": VALID,
            "X-best": VALID | {"weight_g": 100, "battery_hours": 48},
        }
    )
    page = await service.search(
        actor, ProductFilter.model_validate({"sort_by": sort_by, "limit": 3})
    )
    assert [item.product_id for item in page.items] == [ids["X-best"], ids["Y-tie"], ids["Z-tie"]]
    assert page.has_more is True
    full = await service.search(actor, ProductFilter.model_validate({"sort_by": sort_by}))
    assert [item.product_id for item in full.items] == [
        ids[name]
        for name in (
            "X-best",
            "Y-tie",
            "Z-tie",
            "A-bad-string",
            "B-bad-extra",
            "C-unknown",
        )
    ]


async def test_both_numeric_filters_and_other_spec_fields_reject_whole_invalid_json(
    create_products: Any,
) -> None:
    service, actor, ids, _ = await create_products(
        {
            "A-invalid-float": VALID | {"weight_g": 210.0},
            "B-invalid-case": VALID | {"use_cases": ["commute", "commute"]},
            "C-invalid-bool": VALID | {"noise_cancelling": "false"},
            "Z-valid": VALID | {"source": " \u00a0demo\u00a0 ", "battery_hours": 0},
        }
    )
    for criteria in (
        {"max_weight_g": 250},
        {"min_battery_hours": 0},
        {"wearing_style": "over_ear"},
    ):
        page = await service.search(actor, ProductFilter.model_validate(criteria | {"limit": 1}))
        assert [item.product_id for item in page.items] == [ids["Z-valid"]]
        assert page.items[0].specifications.source == "demo"
        assert page.has_more is False


async def test_public_text_filters_keep_literal_exclusion_semantics_after_normalization(
    create_products: Any,
) -> None:
    service, actor, _, _ = await create_products(
        {"A-unknown": VALID | {"weight_g": "bad"}, "Z-valid": VALID}
    )
    for literal in ("%", "a_b", r"C:\demo"):
        page = await service.search(actor, ProductFilter(query=literal))
        assert len(page.items) == 2
        excluded = await service.search(
            actor, ProductFilter(exclude_terms=(literal,), max_weight_g=250)
        )
        assert excluded.items == ()
        assert excluded.has_more is False
