from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ecommerce_agent.commerce.shopping import ProductFilter
from ecommerce_agent.infrastructure.database.agent_shopping import AgentShoppingService
from ecommerce_agent.infrastructure.database.models import CustomerRow, ProductRow, TenantRow
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from ecommerce_agent.security.actor import ActorContext

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
type RetrievalFixture = tuple[AgentShoppingService, ActorContext, dict[str, UUID]]


@pytest_asyncio.fixture
async def retrieval_catalog(migrated_postgres_url: str) -> AsyncIterator[RetrievalFixture]:
    engine = create_async_engine(migrated_postgres_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    tenant, customer = uuid4(), uuid4()
    samples: list[tuple[str, str, str, str, dict[str, object], int]] = [
        *[(f"cup{i}", f"A{i:02}", "日用水杯", "日常饮水", {}, 100 + i)
          for i in range(12)],
        ("bag", "B", "手提包", "日常收纳", {}, 180),
        ("diffuser", "C", "香薰", "居家香氛", {}, 190),
        ("keyboard", "Z1", "无线键盘", "桌面输入", {}, 500),
        ("lamp", "Z2", "桌灯", "办公照明", {}, 400),
        ("charger", "Z3", "多口充电器", "桌面充电", {}, 300),
        ("headphones", "Z4", "静听耳机", "公开商品说明", {
            "product_type": "headphones", "weight_g": 200, "battery_hours": 30,
            "use_cases": ["office"], "source": "published catalog fixture",
        }, 600),
        ("unsourced", "Z5", "规格待核实", "普通商品", {"use_cases": ["office"]}, 200),
        ("sku_only", "office-keyboard", "普通收纳盒", "日常整理", {}, 90),
        ("out_of_stock", "Z6", "办公键盘", "办公输入", {}, 50),
    ]
    ids = {name: uuid4() for name, *_ in samples}
    try:
        async with sessions.begin() as session:
            session.add(TenantRow(id=tenant))
            await session.flush()
            session.add(CustomerRow(tenant_id=tenant, id=customer))
            await session.flush()
            for name, sku, title, description, specs, price in samples:
                session.add(ProductRow(
                    tenant_id=tenant, id=ids[name], sku=sku, name=title,
                    description=description,
                    category="digital" if name in {"keyboard", "charger", "headphones"}
                    else "home", price_minor=price, currency="CNY", is_active=True,
                    version=1, published_revision=1, specifications=specs,
                ))
            await session.flush()
            for name in ids:
                session.add(InventoryRow(
                    tenant_id=tenant, product_id=ids[name],
                    on_hand=0 if name == "out_of_stock" else 10, reserved=0, version=1,
                ))
        yield AgentShoppingService(sessions), ActorContext(
            tenant, customer, subject="retrieval-fixture",
        ), ids
    finally:
        await engine.dispose()


async def test_office_prefers_published_relevance_before_truncation_without_requiring_specs(
    retrieval_catalog: RetrievalFixture,
) -> None:
    service, actor, ids = retrieval_catalog
    result = await service.search(actor, ProductFilter(preferred_use_case="office", limit=4))
    assert {p.product_id for p in result.items} == {
        ids[n] for n in ("keyboard", "lamp", "charger", "headphones")
    }
    assert result.has_more
    keyboard = next(p for p in result.items if p.product_id == ids["keyboard"])
    assert keyboard.specifications.product_type is None
    assert keyboard.specifications.source is None
    strict = await service.search(actor, ProductFilter(use_case="office", limit=20))
    assert [p.product_id for p in strict.items] == [ids["headphones"]]


async def test_multi_query_uses_union_of_public_text_category_and_sourced_use_case(
    retrieval_catalog: RetrievalFixture,
) -> None:
    service, actor, ids = retrieval_catalog
    result = await service.search(actor, ProductFilter(
        query="桌灯", query_terms=("键盘", "充电", "键盘"),
        preferred_use_case="office", limit=20,
    ))
    assert {p.product_id for p in result.items} == {
        ids[n] for n in ("keyboard", "lamp", "charger", "headphones")
    }
    assert len(result.items) == 4 and not result.has_more
    category = await service.search(actor, ProductFilter(query_terms=("digital",)))
    assert {p.product_id for p in category.items} == {
        ids[n] for n in ("keyboard", "charger", "headphones")
    }
    description = await service.search(actor, ProductFilter(query_terms=("照明",)))
    assert [p.product_id for p in description.items] == [ids["lamp"]]


async def test_soft_preference_keeps_unknown_products_and_sku_has_no_relevance_bonus(
    retrieval_catalog: RetrievalFixture,
) -> None:
    service, actor, ids = retrieval_catalog
    result = await service.search(actor, ProductFilter(preferred_use_case="office", limit=20))
    assert ids["unsourced"] in {p.product_id for p in result.items}
    assert ids["cup0"] in {p.product_id for p in result.items}
    ranks = {p.product_id: index for index, p in enumerate(result.items)}
    assert ranks[ids["cup0"]] < ranks[ids["sku_only"]]
    assert ranks[ids["headphones"]] < ranks[ids["cup0"]]


@pytest.mark.parametrize("hard", [
    {"max_weight_g": 250}, {"min_battery_hours": 20}, {"product_type": "headphones"},
])
async def test_preference_cannot_relax_unknown_hard_facets(
    retrieval_catalog: RetrievalFixture, hard: dict[str, object],
) -> None:
    service, actor, ids = retrieval_catalog
    result = await service.search(actor, ProductFilter.model_validate({
        "preferred_use_case": "office", **hard,
    }))
    assert [p.product_id for p in result.items] == [ids["headphones"]]


async def test_discovery_preserves_exclusions_availability_and_explicit_price_sort(
    retrieval_catalog: RetrievalFixture,
) -> None:
    service, actor, ids = retrieval_catalog
    criteria = {"query_terms": ["键盘", "桌灯", "充电"], "preferred_use_case": "office"}
    result = await service.search(actor, ProductFilter.model_validate({
        **criteria, "exclude_terms": ["耳机"], "currency": "CNY",
        "max_price_minor": 450, "sort_by": "price_asc",
    }))
    assert [p.product_id for p in result.items] == [ids["charger"], ids["lamp"]]
    stock = await service.search(actor, ProductFilter.model_validate({
        **criteria, "available_only": False, "sort_by": "price_asc",
    }))
    assert stock.items[0].product_id == ids["out_of_stock"]
    desc = await service.search(actor, ProductFilter.model_validate({
        **criteria, "sort_by": "price_desc",
    }))
    assert [p.product_id for p in desc.items] == [
        ids[n] for n in ("headphones", "keyboard", "lamp", "charger")
    ]


async def test_only_valid_sourced_use_case_can_expand_text_discovery(
    retrieval_catalog: RetrievalFixture,
) -> None:
    service, actor, ids = retrieval_catalog
    result = await service.search(actor, ProductFilter(
        query_terms=("不存在的关键词",), preferred_use_case="office", limit=20,
    ))
    assert [p.product_id for p in result.items] == [ids["headphones"]]


@pytest.mark.parametrize("sort_by", ["weight_asc", "battery_desc"])
async def test_explicit_spec_sort_takes_priority_over_text_preference(
    retrieval_catalog: RetrievalFixture, sort_by: str,
) -> None:
    service, actor, ids = retrieval_catalog
    preference = await service.search(actor, ProductFilter(preferred_use_case="home", limit=1))
    assert preference.items[0].product_id == ids["diffuser"]
    result = await service.search(actor, ProductFilter.model_validate({
        "preferred_use_case": "home", "sort_by": sort_by, "limit": 1,
    }))
    assert result.items[0].product_id == ids["headphones"]
    assert result.has_more
