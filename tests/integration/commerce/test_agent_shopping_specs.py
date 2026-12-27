# ruff: noqa: RUF001
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ecommerce_agent.api.schemas.commerce import StorefrontDetailResponse
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.commerce.shopping import CompareProducts, ProductFilter
from ecommerce_agent.infrastructure.database.agent_shopping import AgentShoppingService
from ecommerce_agent.infrastructure.database.models import CustomerRow, ProductRow, TenantRow
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_storefront import (
    SqlAlchemyStorefrontRepository,
)
from ecommerce_agent.security.actor import ActorContext

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
type ShoppingFixture = tuple[
    AgentShoppingService, ActorContext, dict[str, UUID], SqlAlchemyStorefrontRepository,
]


@pytest_asyncio.fixture
async def published_headphones(migrated_postgres_url: str) -> AsyncIterator[ShoppingFixture]:
    engine = create_async_engine(migrated_postgres_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    tenant, foreign, customer = uuid4(), uuid4(), uuid4()
    ids = {name: uuid4() for name in (
        "unknown", "light", "travel", "in_ear", "tie", "zero", "literal",
        "unavailable", "draft", "archived", "foreign", "unsourced",
    )}
    samples: list[tuple[str, str, int, dict[str, object]]] = [
        ("unknown", "A", 29_900, {}),
        ("light", "B", 24_900, {
            "product_type": "headphones", "wearing_style": "over_ear", "weight_g": 210,
            "battery_hours": 32, "noise_cancelling": False, "use_cases": ["commute", "office"],
        }),
        ("travel", "C", 34_900, {
            "product_type": "headphones", "wearing_style": "over_ear", "weight_g": 265,
            "battery_hours": 48, "noise_cancelling": True, "use_cases": ["commute", "travel"],
        }),
        ("in_ear", "D", 19_900, {
            "product_type": "headphones", "wearing_style": "in_ear", "weight_g": 46,
            "battery_hours": 24, "noise_cancelling": True, "use_cases": ["commute", "sport"],
        }),
        ("tie", "E-TIE", 24_900, {
            "product_type": "headphones", "wearing_style": "over_ear", "weight_g": 210,
            "battery_hours": 32, "noise_cancelling": False, "use_cases": ["office"],
        }),
        ("zero", "F", 9000, {
            "product_type": "headphones", "wearing_style": "over_ear", "weight_g": 100,
            "battery_hours": 0, "noise_cancelling": False, "use_cases": ["commute"],
        }),
        ("literal", "G", 1000, {}),
        ("unavailable", "H", 1000, {
            "product_type": "headphones", "wearing_style": "over_ear", "weight_g": 1,
            "battery_hours": 100, "noise_cancelling": True, "use_cases": ["commute"],
        }),
        ("draft", "I", 1000, {"product_type": "headphones", "weight_g": 1}),
        ("archived", "J", 1000, {"product_type": "headphones", "weight_g": 1}),
        ("foreign", "K", 1000, {
            "product_type": "headphones", "wearing_style": "over_ear", "weight_g": 1,
            "battery_hours": 100, "noise_cancelling": True, "use_cases": ["commute"],
        }),
        ("unsourced", "L", 12_900, {
            "product_type": "headphones", "wearing_style": "over_ear", "weight_g": 1,
            "battery_hours": 100, "noise_cancelling": True, "use_cases": ["commute"],
        }),
    ]
    try:
        async with sessions.begin() as session:
            session.add_all([TenantRow(id=tenant), TenantRow(id=foreign)])
            await session.flush()
            session.add(CustomerRow(tenant_id=tenant, id=customer))
            await session.flush()
            for name, sku, price, specs in samples:
                if specs and name != "unsourced":
                    specs["source"] = "synthetic demo specifications"
                session.add(ProductRow(
                    tenant_id=foreign if name == "foreign" else tenant,
                    id=ids[name], sku=sku,
                    name="文字检索样品" if name == "literal" else f"合成耳机 {name}",
                    description=(
                        r"已发布通勤说明，含100%与a_b和C:\demo。"
                        if name == "literal" else "公开合成规格，限定用途。"
                    ),
                    category="digital", price_minor=price, currency="CNY",
                    is_active=name not in {"draft", "archived"}, version=1,
                    published_revision=None if name == "draft" else 1,
                    archived_at=datetime.now(UTC) if name == "archived" else None,
                    specifications=specs,
                ))
            await session.flush()
            for name in ids:
                session.add(InventoryRow(
                    tenant_id=foreign if name == "foreign" else tenant,
                    product_id=ids[name], on_hand=0 if name == "unavailable" else 24,
                    reserved=0, version=1,
                ))
        yield (
            AgentShoppingService(sessions),
            ActorContext(tenant, customer, subject="shopping-specs-fixture"),
            ids,
            SqlAlchemyStorefrontRepository(sessions),
        )
    finally:
        await engine.dispose()


@pytest.mark.parametrize(("criteria", "names"), [
    ({"max_weight_g": 220}, ["light", "in_ear", "tie", "zero"]),
    ({"min_battery_hours": 30}, ["light", "travel", "tie"]),
    ({"min_battery_hours": 0}, ["light", "travel", "in_ear", "tie", "zero"]),
    ({"noise_cancelling": True}, ["travel", "in_ear"]),
    ({"noise_cancelling": False}, ["light", "tie", "zero"]),
    ({"wearing_style": "over_ear"}, ["light", "travel", "tie", "zero"]),
    ({"use_case": "sport"}, ["in_ear"]),
    ({"product_type": "headphones"}, ["light", "travel", "in_ear", "tie", "zero"]),
    ({"excluded_wearing_styles": ["in_ear"]}, ["light", "travel", "tie", "zero"]),
    ({"excluded_wearing_styles": ["in_ear", "over_ear"]}, []),
])
async def test_hard_specifications_exclude_unknowns_and_hidden_products(
    published_headphones: ShoppingFixture, criteria: dict[str, object], names: list[str],
) -> None:
    service, actor, ids, _ = published_headphones
    result = await service.search(actor, ProductFilter.model_validate({
        "query": "耳机", **criteria,
    }))
    assert [p.product_id for p in result.items] == [ids[name] for name in names]


async def test_all_hard_constraints_apply_before_limit_and_no_match_is_empty(
    published_headphones: ShoppingFixture,
) -> None:
    service, actor, ids, _ = published_headphones
    criteria = {
        "query": "耳机", "product_type": "headphones", "wearing_style": "over_ear",
        "max_weight_g": 250, "min_battery_hours": 30, "noise_cancelling": False,
        "use_case": "commute", "currency": "CNY", "max_price_minor": 30_000,
        "limit": 1,
    }
    result = await service.search(actor, ProductFilter.model_validate(criteria))
    assert [p.product_id for p in result.items] == [ids["light"]]
    assert not result.has_more
    no_match = await service.search(actor, ProductFilter.model_validate({
        **criteria, "max_price_minor": 24_899,
    }))
    assert no_match.items == () and not no_match.has_more


@pytest.mark.parametrize(("sort_by", "names"), [
    ("recommended", ["unknown", "light", "travel", "in_ear", "tie", "zero", "unsourced"]),
    ("price_asc", ["zero", "unsourced", "in_ear", "light", "tie", "unknown", "travel"]),
    ("price_desc", ["travel", "unknown", "light", "tie", "in_ear", "unsourced", "zero"]),
    ("weight_asc", ["in_ear", "zero", "light", "tie", "travel", "unknown", "unsourced"]),
    ("battery_desc", ["travel", "light", "tie", "in_ear", "zero", "unknown", "unsourced"]),
])
async def test_sort_is_deterministic_with_unknowns_last_and_stable_ties(
    published_headphones: ShoppingFixture, sort_by: str, names: list[str],
) -> None:
    service, actor, ids, _ = published_headphones
    for _ in range(2):
        result = await service.search(actor, ProductFilter.model_validate({
            "query": "耳机", "sort_by": sort_by,
        }))
        assert [p.product_id for p in result.items] == [ids[name] for name in names]
    limited = await service.search(actor, ProductFilter.model_validate({
        "query": "耳机", "sort_by": sort_by, "limit": 2,
    }))
    assert [p.product_id for p in limited.items] == [ids[name] for name in names[:2]]
    assert limited.has_more


@pytest.mark.parametrize("term", ["通勤说明", "%", "a_b", r"C:\demo"])
async def test_description_search_and_exclusions_treat_wildcards_literally(
    published_headphones: ShoppingFixture, term: str,
) -> None:
    service, actor, ids, _ = published_headphones
    found = await service.search(actor, ProductFilter(query=term))
    assert [p.product_id for p in found.items] == [ids["literal"]]
    remaining = await service.search(actor, ProductFilter(exclude_terms=(term,)))
    assert ids["literal"] not in {p.product_id for p in remaining.items}
    assert len(remaining.items) == 7


async def test_exclusions_cover_name_sku_and_description(
    published_headphones: ShoppingFixture,
) -> None:
    service, actor, ids, _ = published_headphones
    result = await service.search(actor, ProductFilter(
        query="耳机", exclude_terms=("in_ear", "E-TIE", "限定用途"),
    ))
    assert result.items == ()
    result = await service.search(actor, ProductFilter(
        query="耳机", exclude_terms=("in_ear", "E-TIE"),
    ))
    assert [p.product_id for p in result.items] == [
        ids[n] for n in ("unknown", "light", "travel", "zero", "unsourced")
    ]


async def test_current_public_specifications_and_comparison_preserve_explicit_selection(
    published_headphones: ShoppingFixture,
) -> None:
    service, actor, ids, _ = published_headphones
    result = await service.compare(actor, CompareProducts(
        product_ids=(ids["travel"], ids["light"]),
    ))
    assert [p.product_id for p in result.items] == [ids["travel"], ids["light"]]
    assert result.items[0].specifications.weight_g == 265
    assert result.items[1].specifications.noise_cancelling is False
    assert all(p.specifications.source == "synthetic demo specifications" for p in result.items)
    with pytest.raises(PurchaseError):
        await service.compare(actor, CompareProducts(product_ids=(ids["foreign"],)))
    with pytest.raises(PurchaseError):
        await service.search(
            ActorContext(actor.tenant_id, uuid4(), subject=actor.subject), ProductFilter(),
        )
    with pytest.raises(PurchaseError):
        await service.search(ActorContext(actor.tenant_id, actor.customer_id), ProductFilter())


async def test_storefront_detail_exposes_the_same_published_specifications(
    published_headphones: ShoppingFixture,
) -> None:
    _, actor, ids, repository = published_headphones
    detail = await repository.get_product(actor.tenant_id, ids["light"])
    assert detail is not None
    assert "specifications" in StorefrontDetailResponse.model_fields
    response = StorefrontDetailResponse.model_validate(detail)
    assert response.specifications.weight_g == 210
    assert response.specifications.source == "synthetic demo specifications"
    unknown = await repository.get_product(actor.tenant_id, ids["unknown"])
    assert unknown is not None and unknown.specifications.weight_g is None
    unsourced = await repository.get_product(actor.tenant_id, ids["unsourced"])
    assert unsourced is not None and unsourced.specifications.weight_g is None
    assert unsourced.specifications.source is None
    assert await repository.get_product(actor.tenant_id, ids["foreign"]) is None


async def test_generic_wearing_style_names_use_hard_specs_instead_of_literal_product_names(
    published_headphones: ShoppingFixture,
) -> None:
    service, actor, ids, _ = published_headphones
    matches = await service.search(actor, ProductFilter(
        query="入耳式耳机", product_type="headphones", wearing_style="in_ear",
        currency="CNY", max_price_minor=20000, noise_cancelling=True, use_case="sport",
    ))
    assert [item.product_id for item in matches.items] == [ids["in_ear"]]
    excluded = await service.search(actor, ProductFilter(
        query="入耳式耳机", product_type="headphones", wearing_style="in_ear",
        excluded_wearing_styles=("in_ear",),
    ))
    assert not excluded.items
    contradictory = await service.search(actor, ProductFilter(
        query="入耳式耳机", product_type="headphones", wearing_style="over_ear",
    ))
    assert not contradictory.items
    literal = await service.search(actor, ProductFilter(
        query="品牌入耳式耳机", product_type="headphones", wearing_style="in_ear",
    ))
    assert not literal.items
