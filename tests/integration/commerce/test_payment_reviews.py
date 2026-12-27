import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payment_reviews import SubmitPaymentRecheck
from ecommerce_agent.commerce.payments import PaymentError, PaymentNotification, ProviderSnapshot
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow, OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.payment_review_models import PaymentRecheckRow
from ecommerce_agent.infrastructure.database.payment_reviews import PostgresPaymentReviewRepository
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow, InventoryRow
from tests.integration.commerce.test_payments import PROVIDER, prepared
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("state", ["creating", "open", "processing", "paid", "expired", "review"])
async def test_payment_products_use_order_snapshot_and_owned_images_in_all_states(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    state: str,
) -> None:
    from ecommerce_agent.infrastructure.database.models import ProductRow

    _, payments, order, product_id = await prepared(factory, service)
    payment = await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    image_id, foreign_image_id = uuid4(), uuid4()
    async with factory.begin() as session:
        await session.execute(
            update(PaymentRow).where(PaymentRow.id == payment.payment_id).values(state=state)
        )
        product = await session.get(ProductRow, (MANAGER.tenant_id, product_id))
        assert product is not None
        foreign_values = {
            column.name: getattr(product, column.name) for column in ProductRow.__table__.columns
        }
        session.add(
            ProductRow(
                **{
                    **foreign_values,
                    "tenant_id": FOREIGN.tenant_id,
                    "images": [{"asset_id": str(foreign_image_id), "alt": "Foreign photo"}],
                }
            )
        )
        product.images = [{"asset_id": str(image_id), "alt": "Payment product photo"}]
        product.name = "Changed catalog title"
    repo = PostgresPaymentReviewRepository(factory)
    page = await repo.list(scope(MANAGER), PROVIDER, None)
    detail = await repo.get(scope(MANAGER), payment.payment_id, PROVIDER)
    assert page.items[0].products == detail.payment.products
    item, line = detail.payment.products[0], order.items[0]
    assert (item.product_id, item.name, item.sku, item.quantity) == (
        line.product_id,
        line.name,
        line.sku,
        line.quantity,
    )
    assert [image.asset_id for image in item.images] == [image_id]
    assert str(foreign_image_id) not in detail.model_dump_json()
    assert detail.payment.amount_minor == order.total_amount_minor
    async with factory.begin() as session:
        await session.execute(
            update(ProductRow)
            .where(ProductRow.tenant_id == MANAGER.tenant_id, ProductRow.id == product_id)
            .values(is_active=False)
        )
    assert (await repo.get(scope(MANAGER), payment.payment_id, PROVIDER)).payment.products[
        0
    ].images == ()


async def review_payment(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> UUID:
    _, payments, order, _ = await prepared(factory, service)
    payment = await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    async with factory.begin() as session:
        await session.execute(
            update(PaymentRow).where(PaymentRow.id == payment.payment_id).values(state="review")
        )
    return payment.payment_id


async def test_durable_query_settles_paid_exactly_once(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    body = SubmitPaymentRecheck(client_request_id=uuid4(), reason="核实顾客付款")
    operation = await repo.submit(scope(MANAGER), payment_id, body, uuid4(), PROVIDER)
    assert operation.status == "queued" and operation.finished_at is None
    assert await repo.submit(scope(MANAGER), payment_id, body, uuid4(), PROVIDER) == operation
    work = await PostgresPaymentReviewRepository(factory).claim(PROVIDER)
    assert work and work.operation_id == operation.operation_id
    snapshot = ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "review-transaction")
    await repo.complete(work, snapshot)
    await repo.complete(work, snapshot)
    detail = await repo.get(scope(MANAGER), payment_id, PROVIDER)
    assert detail.payment.state == "paid" and detail.payment.reservation_status == "consumed"
    assert detail.rechecks[0].status == "succeeded" and detail.rechecks[0].outcome == "paid"
    assert "shipping" not in detail.model_dump_json() and "code_url" not in detail.model_dump_json()


@pytest.mark.parametrize("observed", ["open", "processing", "missing", "review", "closed"])
async def test_queries_only_apply_terminal_channel_states(
    observed: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    work = await repo.claim(PROVIDER)
    assert work
    await repo.complete(work, ProviderSnapshot(observed, payment_id.hex))  # type: ignore[arg-type]
    detail = await repo.get(scope(MANAGER), payment_id, PROVIDER)
    assert detail.payment.state == ("expired" if observed == "closed" else "review")
    assert detail.payment.reservation_status == ("released" if observed == "closed" else "held")
    assert detail.rechecks[0].outcome == ("closed" if observed == "closed" else "unresolved")
    assert detail.rechecks[0].observed_state == observed
    assert await PostgresPaymentRepository(factory).claim(PROVIDER) is None


@pytest.mark.parametrize(
    "guard",
    [
        "amount",
        "currency",
        "trade",
        "transaction",
        "order_amount",
        "released",
        "consumed_closed",
        "paid_order_closed",
        "cancelled_closed",
    ],
)
async def test_channel_and_order_consistency_preserve_inventory(
    guard: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    operation = await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    work = await repo.claim(PROVIDER)
    assert work
    async with factory.begin() as session:
        checkout = await session.get(CheckoutRow, (MANAGER.tenant_id, work.payment.order_id))
        order = await session.get(OrderRow, (MANAGER.tenant_id, work.payment.order_id))
        assert checkout and order
        if guard == "order_amount":
            order.total_amount_minor = 201
        elif guard == "released":
            checkout.reservation_status = "released"
        elif guard == "consumed_closed":
            checkout.reservation_status = "consumed"
            order.status = "paid"
        elif guard == "paid_order_closed":
            order.status = "paid"
        elif guard == "cancelled_closed":
            checkout.reservation_status, order.status = "released", "cancelled"
        stock = await session.scalar(select(InventoryRow))
        assert stock
        before = (stock.on_hand, stock.reserved)
    snapshot = ProviderSnapshot(
        "closed" if guard.endswith("closed") else "paid",
        uuid4().hex if guard == "trade" else payment_id.hex,
        201 if guard == "amount" else 200,
        "USD" if guard == "currency" else "CNY",
        None if guard == "transaction" else "review-tx",
    )
    await repo.complete(work, snapshot)
    result = await repo.recheck(scope(MANAGER), payment_id, operation.client_request_id)
    assert result.outcome == ("closed" if guard == "cancelled_closed" else "unresolved")
    async with factory() as session:
        stock = await session.scalar(select(InventoryRow))
        assert stock and (stock.on_hand, stock.reserved) == before


@pytest.mark.parametrize("phase", ["submit", "claim", "complete", "replay", "get", "list"])
async def test_revocation_is_rechecked_at_each_boundary(
    phase: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    body = SubmitPaymentRecheck(client_request_id=uuid4(), reason="query")
    if phase not in {"submit", "get", "list"}:
        await repo.submit(scope(MANAGER), payment_id, body, uuid4(), PROVIDER)
    work = await repo.claim(PROVIDER) if phase == "complete" else None
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
            )
            .values(is_active=False)
        )
    if phase in {"claim", "complete"}:
        if phase == "claim":
            assert await repo.claim(PROVIDER) is None
        else:
            assert work
            await repo.complete(
                work, ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "review-tx")
            )
        async with factory() as session:
            row = await session.scalar(select(PaymentRecheckRow))
            payment = await session.get(PaymentRow, (MANAGER.tenant_id, payment_id))
            assert row and row.status == "cancelled" and row.outcome == "cancelled"
            assert payment and payment.state == "review"
        return
    with pytest.raises(PurchaseError) as error:
        if phase in {"submit", "replay"}:
            await repo.submit(scope(MANAGER), payment_id, body, uuid4(), PROVIDER)
        elif phase == "get":
            await repo.get(scope(MANAGER), payment_id, PROVIDER)
        else:
            await repo.list(scope(MANAGER), PROVIDER)
    assert error.value.code == "PURCHASE_FORBIDDEN"


async def test_manager_tenant_visibility_and_full_actor_request_recovery(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    body = SubmitPaymentRecheck(client_request_id=uuid4(), reason="query")
    operation = await repo.submit(scope(MANAGER), payment_id, body, uuid4(), PROVIDER)
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == EDITOR.tenant_id,
                CatalogMembershipRow.customer_id == EDITOR.customer_id,
            )
            .values(role="catalog_manager")
        )
        session.add(
            CatalogMembershipRow(
                tenant_id=MANAGER.tenant_id,
                customer_id=MANAGER.customer_id,
                actor_subject="other-subject",
                role="catalog_manager",
                is_active=True,
            )
        )
    for who in [
        scope(EDITOR),
        PurchaseScope(MANAGER.tenant_id, MANAGER.customer_id, "other-subject"),
    ]:
        assert (await repo.get(who, payment_id, PROVIDER)).rechecks[0] == operation
        assert (await repo.list(who, PROVIDER)).items[0].payment_id == payment_id
        with pytest.raises(PaymentError) as error:
            await repo.recheck(who, payment_id, body.client_request_id)
        assert error.value.code == "PAYMENT_NOT_FOUND"
    assert not (await repo.list(scope(FOREIGN), PROVIDER)).items
    for operation_read in [
        repo.get(scope(FOREIGN), payment_id, PROVIDER),
        repo.recheck(scope(FOREIGN), payment_id, body.client_request_id),
    ]:
        with pytest.raises(PaymentError):
            await operation_read


async def test_admission_replay_config_cooldown_and_single_active(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    body = SubmitPaymentRecheck(client_request_id=uuid4(), reason="  query   payment  ")
    assert body.reason == "query payment"
    for key in [None, "another-provider"]:
        assert not (await repo.get(scope(MANAGER), payment_id, key)).payment.provider_matches
        with pytest.raises(PaymentError):
            await repo.submit(scope(MANAGER), payment_id, body, uuid4(), key)
    first, replay = await asyncio.gather(
        *[repo.submit(scope(MANAGER), payment_id, body, uuid4(), PROVIDER) for _ in range(2)]
    )
    assert first == replay
    with pytest.raises(PaymentError) as conflict:
        await repo.submit(
            scope(MANAGER),
            payment_id,
            body.model_copy(update={"reason": "changed"}),
            uuid4(),
            PROVIDER,
        )
    assert conflict.value.code == "PAYMENT_CONFLICT"
    with pytest.raises(PaymentError):
        await repo.submit(scope(MANAGER), uuid4(), body, uuid4(), PROVIDER)
    other = SubmitPaymentRecheck(client_request_id=uuid4(), reason="another query")
    with pytest.raises(PaymentError):
        await repo.submit(scope(MANAGER), payment_id, other, uuid4(), PROVIDER)
    assert await repo.claim("another-provider") is None
    work = await repo.claim(PROVIDER)
    assert work
    await repo.fail(work, "PAYMENT_UNAVAILABLE")
    with pytest.raises(PaymentError):
        await repo.submit(scope(MANAGER), payment_id, other, uuid4(), PROVIDER)
    async with factory.begin() as session:
        await session.execute(
            update(PaymentRecheckRow).values(created_at=datetime.now(UTC) - timedelta(seconds=31))
        )
    assert (
        await repo.submit(scope(MANAGER), payment_id, other, uuid4(), PROVIDER)
    ).status == "queued"


async def test_expired_lease_restart_and_three_claim_limit(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    op = await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    old_work = None
    for _ in range(3):
        work = await PostgresPaymentReviewRepository(factory).claim(PROVIDER)
        assert work and work != old_work
        if old_work:
            await repo.complete(
                old_work, ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "late-tx")
            )
            await repo.fail(old_work, "PAYMENT_UNAVAILABLE")
        assert await repo.claim(PROVIDER) is None
        async with factory.begin() as session:
            await session.execute(
                update(PaymentRecheckRow).values(
                    lease_until=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
            await session.execute(
                update(PaymentRow).values(lease_until=datetime.now(UTC) - timedelta(seconds=1))
            )
        await repo.complete(
            work, ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "expired-tx")
        )
        old_work = work
    assert await repo.claim(PROVIDER) is None
    result = await repo.recheck(scope(MANAGER), payment_id, op.client_request_id)
    assert result.status == "failed" and result.outcome == "failed"
    assert (await repo.get(scope(MANAGER), payment_id, PROVIDER)).payment.state == "review"


@pytest.mark.parametrize("timing", ["queued", "running"])
async def test_notification_supersedes_query_and_normal_worker_can_settle(
    timing: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    op = await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    work = await repo.claim(PROVIDER) if timing == "running" else None
    payments = PostgresPaymentRepository(factory)
    assert await payments.notify(
        PROVIDER,
        PaymentNotification("review-notice", payment_id.hex, "notified-tx", 200, "CNY", "a" * 64),
    )
    if work:
        await repo.complete(work, ProviderSnapshot("closed", payment_id.hex))
    else:
        assert await repo.claim(PROVIDER) is None
    assert (
        await repo.recheck(scope(MANAGER), payment_id, op.client_request_id)
    ).outcome == "superseded"
    normal = await payments.claim(PROVIDER)
    assert normal
    await payments.apply(
        normal, ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "notified-tx")
    )
    assert (await repo.get(scope(MANAGER), payment_id, PROVIDER)).payment.state == "paid"


async def test_audit_failure_rolls_back_payment_inventory_and_allows_recovery(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    op = await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    work = await repo.claim(PROVIDER)
    assert work
    original = repo._finish

    async def fail(*args: object, **kwargs: object) -> None:
        raise OSError("PRIVATE_AUDIT_FAILURE")

    monkeypatch.setattr(repo, "_finish", fail)
    with pytest.raises(PurchaseError):
        await repo.complete(work, ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "review-tx"))
    assert (
        await repo.get(scope(MANAGER), payment_id, PROVIDER)
    ).payment.reservation_status == "held"
    assert (
        await repo.recheck(scope(MANAGER), payment_id, op.client_request_id)
    ).status == "running"
    async with factory() as session:
        stock = await session.scalar(select(InventoryRow))
        assert stock and stock.on_hand == 5 and stock.reserved == 2
    monkeypatch.setattr(repo, "_finish", original)
    await repo.complete(work, ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "review-tx"))
    assert (await repo.recheck(scope(MANAGER), payment_id, op.client_request_id)).outcome == "paid"


async def test_concurrent_claims_and_completions_are_exactly_once(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    claims = await asyncio.gather(*[repo.claim(PROVIDER) for _ in range(3)])
    works = [work for work in claims if work is not None]
    assert len(works) == 1
    await asyncio.gather(
        *[
            repo.complete(
                works[0], ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "review-tx")
            )
            for _ in range(2)
        ]
    )
    async with factory() as session:
        stock = await session.scalar(select(InventoryRow))
        assert stock and stock.on_hand == 3 and stock.reserved == 0


async def clone_payments(session: AsyncSession, payment_id: UUID, count: int) -> list[UUID]:
    payment = await session.get(PaymentRow, (MANAGER.tenant_id, payment_id))
    assert payment
    checkout = await session.get(CheckoutRow, (MANAGER.tenant_id, payment.order_id))
    order = await session.get(OrderRow, (MANAGER.tenant_id, payment.order_id))
    assert checkout and order
    order_fields = {
        column.name: getattr(order, column.name) for column in OrderRow.__table__.columns
    }
    checkout_fields = {
        column.name: getattr(checkout, column.name) for column in CheckoutRow.__table__.columns
    }
    payment_fields = {
        column.name: getattr(payment, column.name) for column in PaymentRow.__table__.columns
    }
    pairs = [(uuid4(), uuid4()) for _ in range(count)]
    session.add_all(
        [
            OrderRow(**{**order_fields, "id": order_id, "order_no": f"CLONED-{index}"})
            for index, (order_id, _) in enumerate(pairs)
        ]
    )
    await session.flush()
    session.add_all(
        [CheckoutRow(**{**checkout_fields, "order_id": order_id}) for order_id, _ in pairs]
    )
    await session.flush()
    session.add_all(
        [
            PaymentRow(
                **{
                    **payment_fields,
                    "id": cloned_id,
                    "order_id": order_id,
                    "request_id": uuid4(),
                    "transaction_id": None,
                    "lease": None,
                    "lease_until": None,
                }
            )
            for order_id, cloned_id in pairs
        ]
    )
    await session.flush()
    return [cloned_id for _, cloned_id in pairs]


async def test_payment_and_history_pagination_and_per_payment_cap(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    body = SubmitPaymentRecheck(client_request_id=uuid4(), reason="query")
    op = await repo.submit(scope(MANAGER), payment_id, body, uuid4(), PROVIDER)
    work = await repo.claim(PROVIDER)
    assert work
    await repo.fail(work, "PAYMENT_UNAVAILABLE")
    async with factory.begin() as session:
        ids = await clone_payments(session, payment_id, 22)
        await session.execute(
            update(PaymentRow).where(PaymentRow.id.in_(ids[:3])).values(state="processing")
        )
        row = await session.get(PaymentRecheckRow, (MANAGER.tenant_id, op.operation_id))
        assert row
        fields = {
            column.name: getattr(row, column.name) for column in PaymentRecheckRow.__table__.columns
        }
        await session.execute(
            insert(PaymentRecheckRow),
            [
                {
                    **fields,
                    "id": uuid4(),
                    "client_request_id": uuid4(),
                    "created_at": datetime.now(UTC) - timedelta(seconds=60 + index),
                }
                for index in range(99)
            ],
        )
    assert len((await repo.list(scope(MANAGER), PROVIDER)).items) == 20
    page = await repo.list(scope(MANAGER), PROVIDER, None)
    assert page.has_more and page.next_cursor and len(page.items) == 20
    last = await repo.list(scope(MANAGER), PROVIDER, None, UUID(page.next_cursor))
    assert not last.has_more and len(last.items) == 3
    assert len({item.payment_id for item in page.items + last.items}) == 23
    assert len((await repo.get(scope(MANAGER), payment_id, PROVIDER)).rechecks) == 20
    with pytest.raises(PurchaseError) as error:
        await repo.submit(
            scope(MANAGER),
            payment_id,
            SubmitPaymentRecheck(client_request_id=uuid4(), reason="next"),
            uuid4(),
            PROVIDER,
        )
    assert error.value.code == "PURCHASE_CAPACITY"
    assert (
        await repo.submit(scope(MANAGER), payment_id, body, uuid4(), PROVIDER)
    ).operation_id == op.operation_id


async def test_tenant_history_cap_counts_other_payments(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    op = await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    work = await repo.claim(PROVIDER)
    assert work
    await repo.fail(work, "PAYMENT_UNAVAILABLE")
    async with factory.begin() as session:
        ids = await clone_payments(session, payment_id, 100)
        row = await session.get(PaymentRecheckRow, (MANAGER.tenant_id, op.operation_id))
        assert row
        fields = {
            column.name: getattr(row, column.name) for column in PaymentRecheckRow.__table__.columns
        }
        for target in [payment_id, *ids[:99]]:
            count = 99 if target == payment_id else 100
            await session.execute(
                insert(PaymentRecheckRow),
                [
                    {**fields, "id": uuid4(), "payment_id": target, "client_request_id": uuid4()}
                    for _ in range(count)
                ],
            )
        assert await session.scalar(select(func.count()).select_from(PaymentRecheckRow)) == 10000
    with pytest.raises(PurchaseError) as error:
        await repo.submit(
            scope(MANAGER),
            ids[-1],
            SubmitPaymentRecheck(client_request_id=uuid4(), reason="next"),
            uuid4(),
            PROVIDER,
        )
    assert error.value.code == "PURCHASE_CAPACITY"


@pytest.mark.parametrize("lock", ["order", "inventory"])
async def test_completion_lock_wait_cannot_extend_lease(
    lock: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    op = await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    work = await repo.claim(PROVIDER)
    assert work
    async with factory.begin() as session:
        until = datetime.now(UTC) + timedelta(seconds=0.7)
        await session.execute(update(PaymentRecheckRow).values(lease_until=until))
        await session.execute(update(PaymentRow).values(lease_until=until))
    async with factory.begin() as blocker:
        if lock == "order":
            await blocker.get(
                OrderRow, (MANAGER.tenant_id, work.payment.order_id), with_for_update=True
            )
        else:
            await blocker.scalar(select(InventoryRow).with_for_update())
        pending = asyncio.create_task(
            repo.complete(work, ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "review-tx"))
        )
        await asyncio.sleep(1)
        assert not pending.done()
    if lock == "inventory":
        with pytest.raises(PaymentError) as error:
            await pending
        assert error.value.code == "PAYMENT_UNAVAILABLE"
    else:
        await pending
    assert (
        await repo.get(scope(MANAGER), payment_id, PROVIDER)
    ).payment.reservation_status == "held"
    assert (
        await repo.recheck(scope(MANAGER), payment_id, op.client_request_id)
    ).status == "running"
    reclaimed = await repo.claim(PROVIDER)
    assert reclaimed and reclaimed.payment.lease != work.payment.lease


async def test_duplicate_channel_transaction_never_consumes_again(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    async with factory.begin() as session:
        other_id = (await clone_payments(session, payment_id, 1))[0]
        await session.execute(
            update(PaymentRow).where(PaymentRow.id == other_id).values(transaction_id="existing-tx")
        )
    await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(client_request_id=uuid4(), reason="query"),
        uuid4(),
        PROVIDER,
    )
    work = await repo.claim(PROVIDER)
    assert work
    await repo.complete(work, ProviderSnapshot("paid", payment_id.hex, 200, "CNY", "existing-tx"))
    detail = await repo.get(scope(MANAGER), payment_id, PROVIDER)
    assert detail.payment.state == "review" and detail.payment.reservation_status == "held"
    assert detail.rechecks[0].outcome == "unresolved"
