"""Portfolio cart checkout commits the same durable synthetic job as buy-now."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4, uuid5

import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.api.dependencies import ApiDependencies
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.purchasing import (
    CartChange,
    CheckoutInput,
    PurchaseError,
    PurchaseScope,
    ShippingAddress,
    scope,
)
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.database.merchant_notification_models import (
    MerchantOrderNotificationRow,
)
from ecommerce_agent.infrastructure.database.models import OrderRow, ProductRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    InventoryEventRow,
    InventoryRow,
    PurchaseReceiptRow,
)
from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.portfolio.app import create_portfolio_demo_app
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_CUSTOMER,
    PORTFOLIO_MERCHANT,
    PORTFOLIO_PRODUCT_ID,
    PORTFOLIO_SHIPPING,
    PORTFOLIO_TENANT_ID,
)
from ecommerce_agent.portfolio.purchasing import enqueue_synthetic_payment
from ecommerce_agent.portfolio.seed import seed_portfolio_demo
from tests.integration.api.test_production_sessions import app_lifespan
from tests.integration.portfolio.test_buy_now import service

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
type Factory = async_sessionmaker[AsyncSession]
type DemoCheckout = tuple[Factory, PostgresPurchasingRepository, PaymentService]


@pytest_asyncio.fixture
async def demo_checkout(
    migrated_postgres_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[DemoCheckout]:
    # migrated_postgres_url is always a new, randomly named testcontainer; this
    # fixture never accepts the portfolio/live database environment override.
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("TRUNCATE tenants CASCADE"))
        await seed_portfolio_demo(
            factory, image_service=service(factory, tmp_path), blob_store=FileBlobStore(tmp_path),
        )
        (tmp_path / "web" / "assets").mkdir(parents=True)
        (tmp_path / "web" / "index.html").write_text("<html>test workspace</html>")
        monkeypatch.setenv("APP_ENV", "portfolio-demo")
        app = create_portfolio_demo_app(settings=Settings(
            environment=AppEnvironment.DEMO,
            runtime_role="api",
            database_url=SecretStr(migrated_postgres_url),
            demo_static_dir=str(tmp_path / "web"),
            demo_provider="deterministic",
            portfolio_demo_origin="http://127.0.0.1:8002",
            portfolio_demo_session_key=SecretStr("ab" * 32),
        ))
        async with app_lifespan(app):
            dependencies = cast(ApiDependencies, app.state.ecommerce_agent_api_dependencies)
            assert dependencies.purchasing_service is not None
            assert dependencies.payment_service is not None
            yield (
                factory,
                cast(PostgresPurchasingRepository, dependencies.purchasing_service.repository),
                dependencies.payment_service,
            )
    finally:
        try:
            # Fault injection must not leave corrupted Demo anchors for later modules.
            async with engine.begin() as connection:
                await connection.execute(text("TRUNCATE tenants CASCADE"))
        finally:
            await engine.dispose()


async def command(repo: PostgresPurchasingRepository, quantity: int = 2) -> CheckoutInput:
    who = scope(PORTFOLIO_CUSTOMER)
    cart = await repo.cart(who)
    cart = await repo.change_cart(who, CartChange(
        client_request_id=uuid4(), expected_version=cart.version,
        product_id=PORTFOLIO_PRODUCT_ID, quantity=quantity,
    ), uuid4())
    return CheckoutInput(
        client_request_id=uuid4(), cart_version=cart.version, quote_digest=cart.quote_digest,
        shipping=ShippingAddress.model_validate(PORTFOLIO_SHIPPING),
    )


async def payment(factory: Factory, order_id: UUID) -> PaymentRow | None:
    async with factory() as session:
        return cast(PaymentRow | None, await session.scalar(select(PaymentRow).where(
            PaymentRow.tenant_id == PORTFOLIO_TENANT_ID, PaymentRow.order_id == order_id,
        )))


async def test_demo_cart_checkout_durably_schedules_payment_and_worker_consumes_once(
    demo_checkout: DemoCheckout,
) -> None:
    factory, repo, worker = demo_checkout
    who = scope(PORTFOLIO_CUSTOMER)
    async with factory() as session:
        initial = await session.get(InventoryRow, (who.tenant_id, PORTFOLIO_PRODUCT_ID))
        assert initial is not None
        initial_on_hand, initial_reserved = initial.on_hand, initial.reserved
    request = await command(repo)
    created = await repo.checkout(who, request, uuid4())
    queued = await payment(factory, created.order_id)
    assert queued is not None, "Demo cart checkout must atomically enqueue synthetic payment"
    assert created.status == "pending_payment"
    assert queued.state == "creating" and queued.submitted_at is None
    assert queued.provider_key == "portfolio-synthetic-wechatpay"
    assert queued.channel_account_key == "portfolio-synthetic-account"
    assert queued.customer_id == who.customer_id and queued.actor_subject == who.subject
    assert queued.currency == "CNY" and queued.amount_minor == 59_800
    assert queued.code_url is None and queued.transaction_id is None
    assert not (await repo.cart(who)).items
    assert (await repo.checkout(who, request, uuid4())).order_id == created.order_id
    replayed_payment = await payment(factory, created.order_id)
    assert replayed_payment is not None and replayed_payment.id == queued.id

    assert await worker.tick()
    submitted = await payment(factory, created.order_id)
    assert submitted is not None and submitted.state == "processing"
    async with factory.begin() as session:
        await session.execute(update(PaymentRow).where(PaymentRow.id == queued.id).values(
            next_attempt_at=datetime.now(UTC) - timedelta(seconds=1),
        ))
    assert await worker.tick()
    assert not await worker.tick()
    settled = await repo.checkout(who, request, uuid4())
    assert settled.order_id == created.order_id and settled.status == "paid"
    paid = await payment(factory, created.order_id)
    assert paid is not None and paid.id == queued.id and paid.state == "paid"
    assert paid.transaction_id == "SYNTHETIC-" + queued.id.hex[:24]
    async with factory() as session:
        stock = await session.get(InventoryRow, (who.tenant_id, PORTFOLIO_PRODUCT_ID))
        assert stock is not None
        assert stock.on_hand == initial_on_hand - 2 and stock.reserved == initial_reserved
        assert await session.scalar(select(func.count()).select_from(InventoryEventRow).where(
            InventoryEventRow.order_no == created.order_no,
            InventoryEventRow.operation == "consume",
        )) == 1
        assert await session.scalar(select(func.count()).select_from(
            MerchantOrderNotificationRow,
        ).where(MerchantOrderNotificationRow.order_id == created.order_id)) == 1
        assert await session.scalar(select(func.count()).select_from(PaymentRow).where(
            PaymentRow.order_id == created.order_id,
        )) == 1


@pytest.mark.parametrize("failing_table", ["payments", "purchase_receipts"])
async def test_payment_enqueue_failure_rolls_back_order_receipt_cart_and_reservation(
    demo_checkout: DemoCheckout, failing_table: str,
) -> None:
    factory, repo, _ = demo_checkout
    who = scope(PORTFOLIO_CUSTOMER)
    request = await command(repo)
    before = await repo.cart(who)
    async with factory() as session:
        stock = await session.get(InventoryRow, (who.tenant_id, PORTFOLIO_PRODUCT_ID))
        assert stock is not None
        counters = (stock.on_hand, stock.reserved, stock.version)
        order_count = await session.scalar(select(func.count()).select_from(OrderRow))
        payment_count = await session.scalar(select(func.count()).select_from(PaymentRow))
    async with factory.begin() as session:
        await session.execute(text("""
            CREATE FUNCTION reject_demo_payment() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'isolated test payment failure'; END $$
        """))
        await session.execute(text(f"""
            CREATE TRIGGER reject_demo_payment BEFORE INSERT ON {failing_table}
            FOR EACH ROW EXECUTE FUNCTION reject_demo_payment()
        """))
    try:
        with pytest.raises(PurchaseError) as failed:
            await repo.checkout(who, request, uuid4())
        assert failed.value.code == "PURCHASE_STORAGE_UNAVAILABLE"
        assert await repo.cart(who) == before
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(OrderRow)) == order_count
            assert await session.scalar(
                select(func.count()).select_from(PaymentRow),
            ) == payment_count
            stock = await session.get(InventoryRow, (who.tenant_id, PORTFOLIO_PRODUCT_ID))
            assert stock is not None
            assert (stock.on_hand, stock.reserved, stock.version) == counters
            assert await session.get(PurchaseReceiptRow, (
                who.tenant_id, who.customer_id, who.subject, request.client_request_id,
            )) is None
    finally:
        async with factory.begin() as session:
            await session.execute(text(f"DROP TRIGGER reject_demo_payment ON {failing_table}"))
            await session.execute(text("DROP FUNCTION reject_demo_payment()"))


async def test_default_checkout_and_legacy_replays_do_not_gain_synthetic_payments(
    demo_checkout: DemoCheckout,
) -> None:
    factory, demo, worker = demo_checkout
    core = PostgresPurchasingRepository(factory)
    who = scope(PORTFOLIO_CUSTOMER)
    request = await command(core)
    original = await core.checkout(who, request, uuid4())
    assert original.status == "pending_payment"
    assert await payment(factory, original.order_id) is None
    assert (await demo.order(who, original.order_id)).status == "pending_payment"
    replay = await demo.checkout(who, request, uuid4())
    assert replay.order_id == original.order_id and replay.status == "pending_payment"
    assert await payment(factory, original.order_id) is None
    assert not await worker.tick()
    await core.cancel(who, original.order_id, uuid4())
    assert (await demo.checkout(who, request, uuid4())).status == "cancelled"
    assert await payment(factory, original.order_id) is None


@pytest.mark.parametrize("currency,price", [("USD", 29_900), ("CNY", 0), ("CNY", 100_000_001)])
async def test_demo_auto_payment_rejects_unsupported_money_without_partial_checkout(
    demo_checkout: DemoCheckout, currency: str, price: int,
) -> None:
    factory, repo, _ = demo_checkout
    async with factory.begin() as session:
        await session.execute(update(ProductRow).where(
            ProductRow.tenant_id == PORTFOLIO_TENANT_ID,
            ProductRow.id == PORTFOLIO_PRODUCT_ID,
        ).values(currency=currency, price_minor=price))
    request = await command(repo, quantity=1)
    who = scope(PORTFOLIO_CUSTOMER)
    before = await repo.cart(who)
    with pytest.raises(PurchaseError) as failed:
        await repo.checkout(who, request, uuid4())
    assert failed.value.code == "INVALID_PURCHASE"
    assert await repo.cart(who) == before
    async with factory() as session:
        assert await session.get(PurchaseReceiptRow, (
            who.tenant_id, who.customer_id, who.subject, request.client_request_id,
        )) is None


@pytest.mark.parametrize("identity", ["merchant", "subject"])
async def test_demo_checkout_rejects_any_identity_except_exact_synthetic_customer(
    demo_checkout: DemoCheckout, identity: str,
) -> None:
    factory, repo, _ = demo_checkout
    customer = scope(PORTFOLIO_CUSTOMER)
    who = scope(PORTFOLIO_MERCHANT) if identity == "merchant" else PurchaseScope(
        customer.tenant_id, customer.customer_id, "another-subject",
    )
    cart = await repo.change_cart(who, CartChange(
        client_request_id=uuid4(), expected_version=0,
        product_id=PORTFOLIO_PRODUCT_ID, quantity=1,
    ), uuid4())
    request = CheckoutInput(
        client_request_id=uuid4(), cart_version=cart.version, quote_digest=cart.quote_digest,
        shipping=ShippingAddress.model_validate(PORTFOLIO_SHIPPING),
    )
    with pytest.raises(PurchaseError) as rejected:
        await repo.checkout(who, request, uuid4())
    assert rejected.value.code == "PURCHASE_FORBIDDEN"
    assert await repo.cart(who) == cart
    async with factory() as session:
        assert await session.get(PurchaseReceiptRow, (
            who.tenant_id, who.customer_id, who.subject, request.client_request_id,
        )) is None


@pytest.mark.parametrize("expired", [False, True])
async def test_unsubmitted_cancelled_or_expired_job_releases_without_consuming_or_requeueing(
    demo_checkout: DemoCheckout, expired: bool,
) -> None:
    factory, repo, worker = demo_checkout
    who = scope(PORTFOLIO_CUSTOMER)
    request = await command(repo)
    original = await repo.checkout(who, request, uuid4())
    queued = await payment(factory, original.order_id)
    assert queued is not None
    if expired:
        async with factory.begin() as session:
            past = datetime.now(UTC) - timedelta(seconds=1)
            await session.execute(update(CheckoutRow).where(
                CheckoutRow.order_id == original.order_id,
            ).values(expires_at=past))
            await session.execute(update(PaymentRow).where(
                PaymentRow.id == queued.id,
            ).values(expires_at=past))
    else:
        cancelled = await worker.repository.cancel(who, original.order_id, worker.provider.key)
        assert cancelled.cancel_requested
    assert await worker.tick()
    assert not await worker.tick()
    replay = await repo.checkout(who, request, uuid4())
    assert replay.order_id == original.order_id and replay.status == "cancelled"
    ended = await payment(factory, original.order_id)
    assert ended is not None and ended.id == queued.id
    assert ended.state == "expired" and ended.submitted_at is None
    assert ended.transaction_id is None
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(InventoryEventRow).where(
            InventoryEventRow.order_no == original.order_no,
            InventoryEventRow.operation == "consume",
        )) == 0
        assert await session.scalar(select(func.count()).select_from(InventoryEventRow).where(
            InventoryEventRow.order_no == original.order_no,
            InventoryEventRow.operation == "release",
        )) == 1
        assert await session.scalar(select(func.count()).select_from(
            MerchantOrderNotificationRow,
        ).where(MerchantOrderNotificationRow.order_id == original.order_id)) == 0


@pytest.mark.parametrize("state", ["open", "processing", "review"])
async def test_checkout_replay_never_restarts_the_current_payment_operation(
    demo_checkout: DemoCheckout, state: str,
) -> None:
    factory, repo, _ = demo_checkout
    who = scope(PORTFOLIO_CUSTOMER)
    request = await command(repo)
    original = await repo.checkout(who, request, uuid4())
    queued = await payment(factory, original.order_id)
    assert queued is not None
    async with factory.begin() as session:
        await session.execute(update(PaymentRow).where(PaymentRow.id == queued.id).values(
            state=state, attempts=4, failures=2, cancel_requested=True,
            cancel_reason="user", failure_code="PAYMENT_REVIEW_REQUIRED",
        ))
    assert (await repo.checkout(who, request, uuid4())).order_id == original.order_id
    current = await payment(factory, original.order_id)
    assert current is not None and current.id == queued.id and current.state == state
    assert current.attempts == 4 and current.failures == 2 and current.cancel_requested
    assert current.failure_code == "PAYMENT_REVIEW_REQUIRED"


@pytest.mark.parametrize("corruption,expected", [
    ("scope_tenant", "PURCHASE_FORBIDDEN"),
    ("scope_customer", "PURCHASE_FORBIDDEN"),
    ("scope_subject", "PURCHASE_FORBIDDEN"),
    ("checkout_owner", "PURCHASE_FORBIDDEN"),
    ("order_owner", "PURCHASE_FORBIDDEN"),
    ("cancelled", "ORDER_STATE_CONFLICT"),
    ("expired", "ORDER_STATE_CONFLICT"),
    ("released", "ORDER_STATE_CONFLICT"),
    ("currency", "INVALID_PURCHASE"),
    ("amount", "INVALID_PURCHASE"),
])
async def test_synthetic_enqueue_rechecks_owned_order_money_and_current_lifecycle(
    demo_checkout: DemoCheckout, corruption: str, expected: str,
) -> None:
    factory, _, _ = demo_checkout
    core = PostgresPurchasingRepository(factory)
    who = scope(PORTFOLIO_CUSTOMER)
    request = await command(core)
    original = await core.checkout(who, request, uuid4())
    helper_who = who
    if corruption == "scope_tenant":
        helper_who = PurchaseScope(uuid4(), who.customer_id, who.subject)
    elif corruption == "scope_customer":
        helper_who = PurchaseScope(who.tenant_id, PORTFOLIO_MERCHANT.customer_id, who.subject)
    elif corruption == "scope_subject":
        helper_who = PurchaseScope(who.tenant_id, who.customer_id, "another-subject")
    async with factory.begin() as session:
        checkout = await session.get(CheckoutRow, (who.tenant_id, original.order_id))
        order = await session.get(OrderRow, (who.tenant_id, original.order_id))
        assert checkout is not None and order is not None
        if corruption == "checkout_owner":
            checkout.actor_subject = "another-owner"
        elif corruption == "order_owner":
            order.customer_id = PORTFOLIO_MERCHANT.customer_id
        elif corruption == "cancelled":
            order.status = "cancelled"
        elif corruption == "expired":
            checkout.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        elif corruption == "released":
            checkout.reservation_status = "released"
        elif corruption == "currency":
            order.currency = "USD"
        elif corruption == "amount":
            order.total_amount_minor = 10
        with pytest.raises(PurchaseError) as rejected:
            await enqueue_synthetic_payment(
                session, helper_who, checkout, uuid4(), datetime.now(UTC),
            )
        assert rejected.value.code == expected
    assert await payment(factory, original.order_id) is None


async def test_request_identity_collision_does_not_create_another_order_or_payment(
    demo_checkout: DemoCheckout,
) -> None:
    factory, repo, _ = demo_checkout
    who = scope(PORTFOLIO_CUSTOMER)
    request = await command(repo)
    async with factory.begin() as session:
        existing = await session.scalar(select(PaymentRow))
        assert existing is not None
        existing.request_id = uuid5(request.client_request_id, "portfolio-cart-synthetic-payment")
        existing_id = existing.id
    before = await repo.cart(who)
    with pytest.raises(PurchaseError) as conflict:
        await repo.checkout(who, request, uuid4())
    assert conflict.value.code == "PURCHASE_CONFLICT"
    assert await repo.cart(who) == before
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(OrderRow)) == 1
        assert await session.scalar(select(func.count()).select_from(PaymentRow)) == 1
        existing = await session.scalar(select(PaymentRow))
        assert existing is not None and existing.id == existing_id and existing.state == "paid"
