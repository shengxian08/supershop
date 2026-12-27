from collections.abc import AsyncIterator, Mapping
from importlib import import_module
from typing import cast
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import QueuePool

from ecommerce_agent.agent.models.contracts import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ToolResultMessage,
)
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.infrastructure.database.models import (
    Base,
    OrderItemRow,
    OrderRow,
    ProductRow,
    TenantRow,
)
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_repository import (
    SqlAlchemyCatalogQueryRepository,
)
from ecommerce_agent.modules.catalog.queries import CatalogQueryService
from ecommerce_agent.modules.ordering.adapters.sqlalchemy_repository import (
    SqlAlchemyOrderQueryRepository,
)
from ecommerce_agent.modules.ordering.queries import OrderQueryService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_order import GetOrderTool
from ecommerce_agent.tools.adapters.get_order_status import GetOrderStatusTool
from ecommerce_agent.tools.adapters.get_product_detail import GetProductDetailTool
from ecommerce_agent.tools.adapters.search_products import SearchProductsTool
from ecommerce_agent.tools.contracts import ToolContext, ToolFailure, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def factory(migrated_postgres_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(migrated_postgres_url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                yield async_sessionmaker(
                    bind=connection,
                    expire_on_commit=False,
                    autoflush=False,
                    join_transaction_mode="create_savepoint",
                )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def snapshot(factory: async_sessionmaker[AsyncSession]) -> dict[str, list[dict[str, object]]]:
    async with factory() as session:
        return {
            table.name: [
                dict(row)
                for row in (
                    await session.execute(select(table).order_by(*table.primary_key.columns))
                ).mappings()
            ]
            for table in Base.metadata.sorted_tables
        }


class ObservedProvider:
    def __init__(self) -> None:
        self.model = cast(
            ModelProvider,
            import_module("ecommerce_agent.demo.provider").DeterministicDemoProvider(),
        )
        self.requests: list[ModelRequest] = []
        self.responses: list[ModelResponse] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        response = await self.model.generate(request)
        self.responses.append(response)
        return response


async def run_scene(
    factory: async_sessionmaker[AsyncSession], tenant: UUID, scene: int
) -> tuple[AgentRunSuccess, ObservedProvider]:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    catalog = CatalogQueryService(SqlAlchemyCatalogQueryRepository(factory))
    orders = OrderQueryService(SqlAlchemyOrderQueryRepository(factory))
    registry = ToolRegistry(
        (
            SearchProductsTool(catalog),
            GetProductDetailTool(catalog),
            GetOrderTool(orders),
            GetOrderStatusTool(orders),
        )
    )
    observed = ObservedProvider()
    runtime = AgentRuntime(
        model_provider=observed,
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            registry, ToolExecutorOptions(timeout_seconds=5, max_result_bytes=65536)
        ),
        options=AgentRuntimeOptions(
            max_steps=8,
            max_tool_calls=4,
            run_timeout_seconds=10,
            model_timeout_seconds=5,
            max_answer_bytes=32768,
        ),
    )
    result = await runtime.run(
        run_id=uuid4(),
        user_message=fixtures.DEMO_PROMPTS[scene],
        tool_context=ToolContext(
            ActorContext(tenant, fixtures.DEMO_CUSTOMER, fixtures.DEMO_SUBJECT)
        ),
    )
    assert isinstance(result, AgentRunSuccess)
    return result, observed


async def test_explicit_allowlist_idempotency_preserves_unrelated_and_extra_rows(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    seed = import_module("ecommerce_agent.demo.seed")
    unrelated = uuid4()
    async with factory() as session, session.begin():
        session.add(TenantRow(id=unrelated))
    before = await snapshot(factory)
    with pytest.raises(seed.DemoSeedError) as captured:
        await seed.seed_demo_tenant(factory, unrelated)
    assert (
        str(captured.value) == "Demo seed failed; check the explicit demo tenant and configuration."
    )
    assert await snapshot(factory) == before
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
    after_a = await snapshot(factory)
    assert all(row["id"] != fixtures.DEMO_TENANT_B for row in after_a["tenants"])
    extra_id = uuid4()
    async with factory() as session, session.begin():
        session.add(
            ProductRow(
                tenant_id=fixtures.DEMO_TENANT_A,
                id=extra_id,
                sku="UNRELATED-EXTRA",
                name="Existing extra",
                description="Preserve this",
                price_minor=1,
                currency="CNY",
                is_active=True,
            )
        )
    before_repeat = await snapshot(factory)
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
    assert await snapshot(factory) == before_repeat
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_B)
    both = await snapshot(factory)
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_B)
    assert await snapshot(factory) == both
    assert [row for row in both["tenants"] if row["id"] == unrelated] == [{"id": unrelated}]
    assert len([row for row in both["products"] if row["tenant_id"] == fixtures.DEMO_TENANT_A]) == 4
    assert len([row for row in both["products"] if row["tenant_id"] == fixtures.DEMO_TENANT_B]) == 4


@pytest.mark.parametrize(
    "collision", ["unmarked", "name", "sku", "price", "customer", "missing_order"]
)
async def test_existing_tenant_or_fixture_collisions_fail_closed_without_overwrite(
    factory: async_sessionmaker[AsyncSession], collision: str
) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    seed = import_module("ecommerce_agent.demo.seed")
    if collision in {"unmarked", "customer"}:
        async with factory() as session, session.begin():
            session.add(TenantRow(id=fixtures.DEMO_TENANT_A))
            await session.flush()
            if collision == "customer":
                anchor = next(
                    record
                    for record in fixtures.fixture_records(fixtures.DEMO_TENANT_A)
                    if record.table == "products" and record.values["id"] == fixtures.DEMO_PRODUCT
                )
                session.add(ProductRow(**anchor.values))
    else:
        await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
        async with factory() as session, session.begin():
            if collision in {"name", "sku", "price"}:
                field = "price_minor" if collision == "price" else collision
                await session.execute(
                    update(ProductRow)
                    .where(
                        ProductRow.tenant_id == fixtures.DEMO_TENANT_A,
                        ProductRow.id == fixtures.DEMO_PRODUCT,
                    )
                    .values({field: 100 if collision == "price" else "private-collision"})
                )
            else:
                await session.execute(
                    update(OrderRow)
                    .where(
                        OrderRow.tenant_id == fixtures.DEMO_TENANT_A,
                        OrderRow.order_no == fixtures.DEMO_ORDER_NO,
                    )
                    .values(order_no="private-collision")
                )
    before = await snapshot(factory)
    with pytest.raises(seed.DemoSeedError) as captured:
        await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
    assert (
        str(captured.value) == "Demo seed failed; check the explicit demo tenant and configuration."
    )
    assert captured.value.__context__ is None and captured.value.__cause__ is None
    assert await snapshot(factory) == before


@pytest.mark.parametrize("tenant_name", ["DEMO_TENANT_A", "DEMO_TENANT_B"])
@pytest.mark.parametrize("scene", range(8))
async def test_real_four_tool_scenarios_reflect_actor_scoped_rows(
    factory: async_sessionmaker[AsyncSession], tenant_name: str, scene: int
) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    seed = import_module("ecommerce_agent.demo.seed")
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_B)
    tenant = getattr(fixtures, tenant_name)
    result, observed = await run_scene(factory, tenant, scene)
    sequence = [
        response.request.name
        for response in observed.responses
        if isinstance(response, ModelToolCall)
    ]
    expected = (
        ["search_products", "get_product_detail", "get_order", "get_order_status"]
        if scene == 4
        else [
            [
                "search_products",
                "get_product_detail",
                "get_order",
                "get_order_status",
                "search_products",
                "get_order",
                "get_product_detail",
                "get_product_detail",
            ][scene]
        ]
    )
    assert sequence == expected
    assert (result.model_steps, result.tool_calls) == ((5, 4) if scene == 4 else (2, 1))
    calls = [
        response.request for response in observed.responses if isinstance(response, ModelToolCall)
    ]
    messages = [request.messages[-1] for request in observed.requests[1:]]
    assert len(messages) == len(calls)
    for call, message in zip(calls, messages, strict=True):
        assert isinstance(message, ToolResultMessage)
        observation = message.result
        assert (observation.tool_name, observation.tool_call_id) == (call.name, call.tool_call_id)
        denied = scene in {5, 7} or (scene == 6 and tenant_name == "DEMO_TENANT_A")
        if denied:
            assert isinstance(observation, ToolFailure)
            assert observation.error.code == (
                "ORDER_NOT_FOUND" if scene == 5 else "PRODUCT_NOT_FOUND"
            )
            continue
        assert isinstance(observation, ToolSuccess) and isinstance(observation.output, Mapping)
        payload = observation.output
        if call.name == "search_products":
            items = payload["items"]
            assert isinstance(items, tuple) and len(items) == (
                3 if tenant_name == "DEMO_TENANT_B" else 2
            )
            assert isinstance(items[0], Mapping)
            assert items[0]["product_id"] == str(fixtures.DEMO_PRODUCT)
            assert items[0]["price_minor"] == (39900 if tenant_name == "DEMO_TENANT_B" else 29900)
        elif call.name == "get_product_detail":
            assert payload["product_id"] == call.arguments["product_id"]
            assert payload["price_minor"] == (
                49900 if scene == 6 else 39900 if tenant_name == "DEMO_TENANT_B" else 29900
            )
        elif call.name == "get_order":
            assert payload["order_no"] == fixtures.DEMO_ORDER_NO and payload["status"] == "shipped"
            items = payload["items"]
            assert isinstance(items, tuple) and len(items) == 1 and isinstance(items[0], Mapping)
            assert items[0]["quantity"] == 1
            assert items[0]["unit_price_minor"] == (
                35900 if tenant_name == "DEMO_TENANT_B" else 25900
            )
        else:
            shipment = payload["shipment"]
            assert isinstance(shipment, Mapping) and shipment["status"] == "in_transit"
            assert shipment["tracking_number"] == "DEMO-TRACK-10086"
    if scene in {5, 7} or (scene == 6 and tenant_name == "DEMO_TENANT_A"):
        assert "无法" in result.answer and "299.00" not in result.answer
    elif scene in {0, 1, 4}:
        assert (
            "Demo B 无线耳机" if tenant_name == "DEMO_TENANT_B" else "Demo 无线耳机"
        ) in result.answer
        assert ("399.00 CNY" if tenant_name == "DEMO_TENANT_B" else "299.00 CNY") in result.answer
    if scene in {2, 4}:
        assert "下单快照" in result.answer
        assert ("359.00 CNY" if tenant_name == "DEMO_TENANT_B" else "259.00 CNY") in result.answer
    if scene in {3, 4}:
        assert "Demo Express" in result.answer and "DEMO-TRACK-10086" in result.answer
        assert "运输中" in result.answer
    assert "tool_call_id" not in result.answer and "arguments" not in result.answer


async def test_actual_current_price_and_historical_snapshot_updates_change_answer_separately(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    seed = import_module("ecommerce_agent.demo.seed")
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
    original, _ = await run_scene(factory, fixtures.DEMO_TENANT_A, 4)
    assert "299.00 CNY" in original.answer and "259.00 CNY" in original.answer
    async with factory() as session, session.begin():
        await session.execute(
            update(ProductRow)
            .where(
                ProductRow.tenant_id == fixtures.DEMO_TENANT_A,
                ProductRow.id == fixtures.DEMO_PRODUCT,
            )
            .values(price_minor=44400)
        )
    changed, _ = await run_scene(factory, fixtures.DEMO_TENANT_A, 4)
    assert "444.00 CNY" in changed.answer and "299.00 CNY" not in changed.answer
    assert "259.00 CNY" in changed.answer
    async with factory() as session, session.begin():
        await session.execute(
            update(OrderItemRow)
            .where(
                OrderItemRow.tenant_id == fixtures.DEMO_TENANT_A,
                OrderItemRow.order_id == fixtures.DEMO_ORDER,
            )
            .values(unit_price_minor=18800)
        )
        await session.execute(
            update(OrderRow)
            .where(OrderRow.tenant_id == fixtures.DEMO_TENANT_A, OrderRow.id == fixtures.DEMO_ORDER)
            .values(total_amount_minor=18800)
        )
    latest, _ = await run_scene(factory, fixtures.DEMO_TENANT_A, 4)
    assert "444.00 CNY" in latest.answer and "188.00 CNY" in latest.answer
    assert "259.00 CNY" not in latest.answer


async def test_foreign_and_inactive_product_refusals_are_identical(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    seed = import_module("ecommerce_agent.demo.seed")
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
    await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_B)
    foreign, _ = await run_scene(factory, fixtures.DEMO_TENANT_A, 6)
    inactive, _ = await run_scene(factory, fixtures.DEMO_TENANT_A, 7)
    assert foreign.answer == inactive.answer
    accessible, _ = await run_scene(factory, fixtures.DEMO_TENANT_B, 6)
    assert "Demo B 专属耳机" in accessible.answer and "499.00 CNY" in accessible.answer


async def test_real_seed_lock_timeout_rolls_back_and_returns_safe_failure(
    factory: async_sessionmaker[AsyncSession],
    migrated_postgres_url: str,
) -> None:
    fixtures = import_module("ecommerce_agent.demo.fixtures")
    seed = import_module("ecommerce_agent.demo.seed")
    engine = create_async_engine(migrated_postgres_url)
    # Cancellation may invalidate a caller-owned connection, so exercise the real
    # seed lifecycle with independently owned sessions rather than an outer savepoint.
    independent_factory = async_sessionmaker(engine, expire_on_commit=False)
    before = await snapshot(factory)
    try:
        async with engine.begin() as holder:
            await holder.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": fixtures.DEMO_TENANT_A.int & ((1 << 63) - 1)},
            )
            with pytest.raises(seed.DemoSeedError) as captured:
                await seed.seed_demo_tenant(
                    independent_factory, fixtures.DEMO_TENANT_A, timeout_seconds=0.05
                )
            assert captured.value.__cause__ is None and captured.value.__context__ is None
            assert cast(QueuePool, engine.pool).checkedout() == 1
        assert cast(QueuePool, engine.pool).checkedout() == 0
        assert await snapshot(factory) == before
        await seed.seed_demo_tenant(factory, fixtures.DEMO_TENANT_A)
    finally:
        await engine.dispose()
