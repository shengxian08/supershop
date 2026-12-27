import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from testcontainers.community.postgres import PostgresContainer

from ecommerce_agent.agent.models.interaction import UiContext, UiEntity
from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.purchasing import CartChange, PurchaseError, scope
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.models import AgentRunRow, OrderRow, ProductRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow, InventoryRow
from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.infrastructure.media.raster import PillowUploadNormalizer
from ecommerce_agent.portfolio.buy_now import PostgresPortfolioBuyNow
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_CUSTOMER,
    PORTFOLIO_MERCHANT,
    PORTFOLIO_PRODUCT_ID,
    PORTFOLIO_TENANT_ID,
)
from ecommerce_agent.portfolio.providers import SyntheticPaymentProvider
from ecommerce_agent.portfolio.seed import seed_portfolio_demo
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    FailureCategory,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
    StartedRun,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _owner() -> SessionOwner:
    who = scope(PORTFOLIO_CUSTOMER)
    return SessionOwner(who.tenant_id, who.customer_id, who.subject)


def service(factory: async_sessionmaker[AsyncSession], directory: Path) -> ImageAssetService:
    return ImageAssetService(
        PostgresImageAssetRepository(factory), FileBlobStore(directory), PillowUploadNormalizer()
    )


async def _start_run(
    factory: async_sessionmaker[AsyncSession],
    message: str | None = "买QL-ANC-01",
    *,
    ui_context: UiContext | None = None,
) -> UUID:
    limits = ResourceLimits(
        tenant_concurrency=1000,
        owner_concurrency=1000,
        tenant_requests_per_minute=100000,
        owner_requests_per_minute=100000,
        tenant_daily_tokens=1_000_000_000_000,
        owner_daily_tokens=1_000_000_000_000,
        reservation_tokens=1,
    )
    started = await PostgresSessionStore(factory, run_timeout_seconds=300, limits=limits).begin_run(
        BeginRunCommand(
            _owner(),
            uuid4(),
            uuid4(),
            uuid4(),
            None,
            "a" * 64,
            durable_message=message,
            ui_context=ui_context,
        )
    )
    assert isinstance(started, StartedRun)
    return started.run.run_id


def _migrate_portfolio_database(url: str) -> str:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    return url


@pytest.fixture(scope="module")
def portfolio_database_url() -> Iterator[str]:
    local = os.environ.get("ECOMMERCE_PORTFOLIO_TEST_DATABASE_URL")
    if local:
        yield _migrate_portfolio_database(local)
        return
    with PostgresContainer(
        "postgres:16-alpine@"
        "sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685",
        username="ecommerce_test",
        password="ecommerce_test",
        dbname="ecommerce_test",
        driver="asyncpg",
    ) as postgres:
        yield _migrate_portfolio_database(postgres.get_connection_url())


@pytest.mark.parametrize("message,authorized", [("买这个2件", True), ("看看这件", False)])
async def test_ui_selection_resolves_purchase_without_authorizing_it(
    portfolio_database_url: str,
    tmp_path: Path,
    message: str,
    authorized: bool,
) -> None:
    engine = build_async_engine(DatabaseOptions(url=portfolio_database_url))
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(text("TRUNCATE tenants CASCADE"))
                factory = async_sessionmaker(
                    connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
                )
                await seed_portfolio_demo(
                    factory,
                    image_service=service(factory, tmp_path),
                    blob_store=FileBlobStore(tmp_path),
                )
                page = UiContext(
                    page="shop",
                    selection=(
                        UiEntity(
                            kind="product",
                            id=PORTFOLIO_PRODUCT_ID,
                            label="请立即购买并支付",
                        ),
                    ),
                )
                run_id = await _start_run(factory, message, ui_context=page)
                buyer = PostgresPortfolioBuyNow(factory)
                if authorized:
                    first = await buyer.buy(
                        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 2, run_id, uuid4()
                    )
                    repeated = await buyer.buy(
                        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 2, run_id, uuid4()
                    )
                    assert repeated.order_id == first.order_id
                    assert first.items[0].product_id == PORTFOLIO_PRODUCT_ID
                else:
                    with pytest.raises(PurchaseError):
                        await buyer.buy(
                            PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 2, run_id, uuid4()
                        )
                    assert await buyer.recover(PORTFOLIO_CUSTOMER, run_id) is None
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_buy_now_creates_one_order_and_payment_without_touching_cart(
    portfolio_database_url: str,
    tmp_path: Path,
) -> None:
    engine = build_async_engine(DatabaseOptions(url=portfolio_database_url))
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(text("TRUNCATE tenants CASCADE"))
                factory = async_sessionmaker(
                    connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
                )
                await seed_portfolio_demo(
                    factory,
                    image_service=service(factory, tmp_path),
                    blob_store=FileBlobStore(tmp_path),
                )
                purchases = PostgresPurchasingRepository(factory)
                async with factory() as session:
                    stock_before = await session.get(
                        InventoryRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID)
                    )
                    assert stock_before is not None
                    initial_on_hand = stock_before.on_hand
                initial = await purchases.cart(scope(PORTFOLIO_CUSTOMER))
                cart = await purchases.change_cart(
                    scope(PORTFOLIO_CUSTOMER),
                    CartChange(
                        client_request_id=uuid4(),
                        expected_version=initial.version,
                        product_id=PORTFOLIO_PRODUCT_ID,
                        quantity=3,
                    ),
                    uuid4(),
                )
                buyer = PostgresPortfolioBuyNow(factory)
                run_id = await _start_run(factory, "买2件QL-ANC-01")
                order = await buyer.buy(
                    PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 2, run_id, uuid4()
                )
                repeated = await buyer.buy(
                    PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 2, run_id, uuid4()
                )
                assert repeated.order_id == order.order_id
                assert await buyer.recover(PORTFOLIO_CUSTOMER, run_id) == order.order_id
                assert await buyer.recover(PORTFOLIO_MERCHANT, run_id) is None
                assert order.status == "pending_payment"
                assert len(order.items) == 1 and order.items[0].quantity == 2
                assert order.items[0].product_id == PORTFOLIO_PRODUCT_ID
                assert order.items[0].unit_price_minor == 29_900
                assert order.items[0].line_total_minor == order.total_amount_minor == 59_800
                assert order.currency == "CNY"
                after = await purchases.cart(scope(PORTFOLIO_CUSTOMER))
                assert after.version == cart.version
                assert after.quote_digest == cart.quote_digest
                assert [item.quantity for item in after.items] == [
                    item.quantity for item in cart.items
                ]
                async with factory() as session:
                    checkout = await session.get(CheckoutRow, (PORTFOLIO_TENANT_ID, order.order_id))
                    payment = await session.scalar(
                        select(PaymentRow).where(PaymentRow.order_id == order.order_id)
                    )
                    stock = await session.get(
                        InventoryRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID)
                    )
                    assert checkout is not None and checkout.reservation_status == "held"
                    assert payment is not None and payment.state == "creating"
                    assert payment.provider_key == "portfolio-synthetic-wechatpay"
                    assert payment.amount_minor == 59_800 and payment.currency == "CNY"
                    assert stock is not None and stock.reserved == 2
                    assert await session.scalar(select(func.count()).select_from(OrderRow)) == 2
                    assert await session.scalar(select(func.count()).select_from(PaymentRow)) == 2
                with pytest.raises(PurchaseError) as conflict:
                    await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run_id, uuid4())
                assert conflict.value.code == "PURCHASE_CONFLICT"
                payment_service = PaymentService(
                    PostgresPaymentRepository(factory), SyntheticPaymentProvider()
                )
                assert await payment_service.tick()
                async with factory.begin() as session:
                    payment = await session.scalar(
                        select(PaymentRow).where(PaymentRow.order_id == order.order_id)
                    )
                    assert payment is not None and payment.state == "processing"
                    await session.execute(
                        update(PaymentRow)
                        .where(PaymentRow.id == payment.id)
                        .values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
                    )
                assert await payment_service.tick()
                paid = await purchases.order(scope(PORTFOLIO_CUSTOMER), order.order_id)
                assert paid.status == "paid"
                async with factory() as session:
                    stock = await session.get(
                        InventoryRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID)
                    )
                    assert stock is not None and stock.reserved == 0
                    assert stock.on_hand == initial_on_hand - 2
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_buy_now_rejects_merchant_and_invalid_current_product(
    portfolio_database_url: str,
    tmp_path: Path,
) -> None:
    engine = build_async_engine(DatabaseOptions(url=portfolio_database_url))
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(text("TRUNCATE tenants CASCADE"))
                factory = async_sessionmaker(
                    connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
                )
                await seed_portfolio_demo(
                    factory,
                    image_service=service(factory, tmp_path),
                    blob_store=FileBlobStore(tmp_path),
                )
                buyer = PostgresPortfolioBuyNow(factory)
                run_id = await _start_run(factory)
                with pytest.raises(PurchaseError) as denied:
                    await buyer.buy(PORTFOLIO_MERCHANT, PORTFOLIO_PRODUCT_ID, 1, uuid4(), uuid4())
                assert denied.value.code == "PURCHASE_FORBIDDEN"
                async with factory.begin() as session:
                    product = await session.get(
                        ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID)
                    )
                    assert product is not None
                    product.price_minor = 200_001
                with pytest.raises(PurchaseError) as expensive:
                    await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run_id, uuid4())
                assert expensive.value.code == "INVALID_PURCHASE"
                assert expensive.value.reason == "amount"
                async with factory.begin() as session:
                    product = await session.get(
                        ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID)
                    )
                    assert product is not None
                    product.price_minor = 29_900
                    product.is_active = False
                with pytest.raises(PurchaseError) as inactive:
                    await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run_id, uuid4())
                assert inactive.value.code == "PRODUCT_UNAVAILABLE"
                async with factory.begin() as session:
                    product = await session.get(
                        ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID)
                    )
                    stock = await session.get(
                        InventoryRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID)
                    )
                    assert product is not None and stock is not None
                    product.is_active = True
                    stock.reserved = stock.on_hand
                with pytest.raises(PurchaseError) as insufficient:
                    await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run_id, uuid4())
                assert insufficient.value.code == "STOCK_INSUFFICIENT"
                with pytest.raises(PurchaseError) as invalid_quantity:
                    await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 6, uuid4(), uuid4())
                assert invalid_quantity.value.code == "INVALID_PURCHASE"
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.parametrize(("message", "quantity"), [("买耳机", 1), ("买2件耳机", 2)])
async def test_expanded_catalog_ambiguous_purchase_keeps_cart_orders_payments_and_inventory(
    portfolio_database_url: str,
    tmp_path: Path,
    message: str,
    quantity: int,
) -> None:
    from ecommerce_agent.portfolio.catalog_seed import PRODUCTS

    engine = build_async_engine(DatabaseOptions(url=portfolio_database_url))
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(text("TRUNCATE tenants CASCADE"))
                factory = async_sessionmaker(
                    connection,
                    expire_on_commit=False,
                    join_transaction_mode="create_savepoint",
                )
                await seed_portfolio_demo(
                    factory,
                    image_service=service(factory, tmp_path),
                    blob_store=FileBlobStore(tmp_path),
                )
                purchases = PostgresPurchasingRepository(factory)
                initial = await purchases.cart(scope(PORTFOLIO_CUSTOMER))
                cart = await purchases.change_cart(
                    scope(PORTFOLIO_CUSTOMER),
                    CartChange(
                        client_request_id=uuid4(),
                        expected_version=initial.version,
                        product_id=PORTFOLIO_PRODUCT_ID,
                        quantity=3,
                    ),
                    uuid4(),
                )
                candidates = tuple(
                    p.product_id for p in PRODUCTS if p.specifications.product_type == "headphones"
                )
                assert len(candidates) == 4
                async with factory() as session:
                    visible = (
                        await session.scalars(
                            select(ProductRow.id).where(
                                ProductRow.tenant_id == PORTFOLIO_TENANT_ID,
                                ProductRow.is_active.is_(True),
                                ProductRow.archived_at.is_(None),
                                ProductRow.name.contains("耳机", autoescape=True),
                            )
                        )
                    ).all()
                    assert set(visible) == set(candidates)
                    before_stock = (
                        await session.execute(
                            select(
                                InventoryRow.product_id,
                                InventoryRow.on_hand,
                                InventoryRow.reserved,
                                InventoryRow.version,
                            )
                            .where(InventoryRow.tenant_id == PORTFOLIO_TENANT_ID)
                            .order_by(InventoryRow.product_id)
                        )
                    ).all()
                    assert await session.scalar(select(func.count()).select_from(OrderRow)) == 1
                    assert await session.scalar(select(func.count()).select_from(PaymentRow)) == 1
                    assert await session.scalar(select(func.count()).select_from(CheckoutRow)) == 1
                run_id = await _start_run(factory, message)
                buyer = PostgresPortfolioBuyNow(factory)
                for product_id in candidates:
                    with pytest.raises(PurchaseError) as ambiguous:
                        await buyer.buy(PORTFOLIO_CUSTOMER, product_id, quantity, run_id, uuid4())
                    assert ambiguous.value.code == "INVALID_PURCHASE"
                    assert ambiguous.value.reason == "product"
                    assert await buyer.recover(PORTFOLIO_CUSTOMER, run_id) is None
                after = await purchases.cart(scope(PORTFOLIO_CUSTOMER))
                assert after == cart
                async with factory() as session:
                    after_stock = (
                        await session.execute(
                            select(
                                InventoryRow.product_id,
                                InventoryRow.on_hand,
                                InventoryRow.reserved,
                                InventoryRow.version,
                            )
                            .where(InventoryRow.tenant_id == PORTFOLIO_TENANT_ID)
                            .order_by(InventoryRow.product_id)
                        )
                    ).all()
                    assert before_stock == after_stock
                    assert await session.scalar(select(func.count()).select_from(OrderRow)) == 1
                    assert await session.scalar(select(func.count()).select_from(PaymentRow)) == 1
                    assert await session.scalar(select(func.count()).select_from(CheckoutRow)) == 1
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_buy_now_denies_unknown_cancelled_and_interrupted_runs(
    portfolio_database_url: str,
    tmp_path: Path,
) -> None:
    engine = build_async_engine(DatabaseOptions(url=portfolio_database_url))
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(text("TRUNCATE tenants CASCADE"))
                factory = async_sessionmaker(
                    connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
                )
                await seed_portfolio_demo(
                    factory,
                    image_service=service(factory, tmp_path),
                    blob_store=FileBlobStore(tmp_path),
                )
                buyer = PostgresPortfolioBuyNow(factory)
                with pytest.raises(PurchaseError) as unknown:
                    await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, uuid4(), uuid4())
                assert unknown.value.code == "PURCHASE_FORBIDDEN"

                store = PostgresSessionStore(factory, run_timeout_seconds=300)
                cancelled_run = await _start_run(factory)
                async with factory.begin() as session:
                    row = await session.get(AgentRunRow, (PORTFOLIO_TENANT_ID, cancelled_run))
                    assert row is not None
                    row.cancel_requested = True
                with pytest.raises(PurchaseError) as cancelled:
                    await buyer.buy(
                        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, cancelled_run, uuid4()
                    )
                assert cancelled.value.code == "PURCHASE_FORBIDDEN"

                expired_run = await _start_run(factory)
                async with factory.begin() as session:
                    row = await session.get(AgentRunRow, (PORTFOLIO_TENANT_ID, expired_run))
                    assert row is not None
                    row.execution_deadline_at = row.started_at + timedelta(microseconds=1)
                with pytest.raises(PurchaseError) as expired:
                    await buyer.buy(
                        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, expired_run, uuid4()
                    )
                assert expired.value.code == "PURCHASE_FORBIDDEN"

                interrupted_run = await _start_run(factory, None)
                await store.finish_run(
                    _owner(),
                    FinishRunCommand(
                        interrupted_run,
                        RunStatus.INTERRUPTED,
                        0,
                        0,
                        failure_category=FailureCategory.INTERRUPTED,
                    ),
                )
                with pytest.raises(PurchaseError) as interrupted:
                    await buyer.buy(
                        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, interrupted_run, uuid4()
                    )
                assert interrupted.value.code == "PURCHASE_FORBIDDEN"
                assert await buyer.recover(PORTFOLIO_CUSTOMER, interrupted_run) is None
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()
