"""Real database tests for callback durability, original binding and recovery."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Literal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import (
    AfterSaleAction,
    AfterSaleInput,
    RefundError,
    RefundSnapshot,
    RefundWork,
)
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import CartChange, CheckoutInput, PurchaseError, scope
from ecommerce_agent.commerce.refund_notifications import RefundNotification
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import (
    AfterSaleEventRow,
    AfterSaleRow,
    RefundRow,
)
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow, OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow, InventoryEventRow
from ecommerce_agent.infrastructure.database.refund_notification_models import RefundNotificationRow
from ecommerce_agent.infrastructure.database.refund_notifications import (
    PostgresRefundNotificationRepository,
)
from tests.integration.commerce.test_aftersales import approved, requested
from tests.integration.commerce.test_payments import PROVIDER
from tests.integration.commerce.test_purchasing import address
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def notice(work: RefundWork) -> RefundNotification:
    cmd = work.command
    return RefundNotification(
        uuid4().hex,
        "a" * 64,
        cmd.refund_no,
        cmd.trade_no,
        cmd.transaction_id,
        "channel-refund",
        cmd.total_minor,
        cmd.refund_minor,
        "succeeded",
    )


def snapshot(
    work: RefundWork,
    state: Literal["missing", "processing", "succeeded", "closed", "abnormal"] = "succeeded",
) -> RefundSnapshot:
    cmd = work.command
    return RefundSnapshot(
        state,
        cmd.refund_no,
        cmd.trade_no,
        cmd.total_minor,
        cmd.refund_minor,
        cmd.currency,
        cmd.transaction_id,
        "channel-refund",
    )


async def submitted(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> tuple[PostgresAfterSaleRepository, PostgresRefundNotificationRepository, RefundWork]:
    repo, _, _ = await approved(factory, service)
    work = await repo.claim(PROVIDER)
    assert work is not None and await repo.mark_submitted(work)
    return repo, PostgresRefundNotificationRepository(factory), work


async def inbox_due(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory.begin() as session:
        await session.execute(
            update(RefundNotificationRow)
            .values(
                next_attempt_at=func.now() - timedelta(seconds=1),
                lease_until=func.now() - timedelta(seconds=1),
            )
            .where(RefundNotificationRow.lease.is_not(None))
        )
        await session.execute(
            update(RefundNotificationRow).values(
                next_attempt_at=func.now() - timedelta(seconds=1),
            )
        )


async def test_notification_durable_dedupe_and_original_worker_race(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, inbox, original = await submitted(factory, service)
    event = notice(original)
    await asyncio.gather(*(inbox.notify(PROVIDER, event) for _ in range(6)))
    with pytest.raises(RefundError):
        await inbox.notify(PROVIDER, replace(event, digest="b" * 64))
    fresh = PostgresRefundNotificationRepository(factory)
    work = await fresh.claim(PROVIDER)
    assert work is not None and await fresh.claim(PROVIDER) is None
    await asyncio.gather(
        repo.apply(original, snapshot(original)), fresh.apply(work, snapshot(original))
    )
    await inbox.notify(PROVIDER, event)
    assert (await repo.get(scope(MANAGER), original.case_id)).case.status == "refunded"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundNotificationRow)) == 1
        row = await session.scalar(select(RefundNotificationRow))
        assert row is not None and row.state == "done"
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AfterSaleEventRow)
                .where(AfterSaleEventRow.action == "refund_succeeded")
            )
            == 1
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(InventoryEventRow)
                .where(InventoryEventRow.operation == "return")
            )
            == 1
        )


@pytest.mark.parametrize(
    "mismatch",
    [
        "provider",
        "refund_no",
        "trade_no",
        "transaction_id",
        "total_minor",
        "refund_minor",
        "currency",
        "channel_refund_id",
        "unsubmitted",
    ],
)
async def test_notification_rejects_unknown_or_mismatched_original(
    mismatch: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, inbox, original = await submitted(factory, service)
    event = notice(original)
    key = PROVIDER
    if mismatch == "provider":
        key = "other-provider"
    elif mismatch == "unsubmitted":
        async with factory.begin() as session:
            await session.execute(update(RefundRow).values(submitted_at=None))
    elif mismatch == "channel_refund_id":
        await repo.apply(original, snapshot(original, "processing"))
        event = replace(event, channel_refund_id="wrong-channel")
    else:
        values: dict[str, object] = {
            "refund_no": uuid4().hex,
            "trade_no": uuid4().hex,
            "transaction_id": "wrong",
            "total_minor": 1,
            "refund_minor": 1,
            "currency": "USD",
        }
        event = replace(event, **{mismatch: values[mismatch]})  # type: ignore[arg-type]
    with pytest.raises(RefundError, match="Refund operation"):
        await inbox.notify(key, event)
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundNotificationRow)) == 0


async def test_review_recovers_success_without_current_approver_and_late_failure_cannot_downgrade(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, inbox, original = await submitted(factory, service)
    await repo.fail(original, "REFUND_REVIEW_REQUIRED")
    async with factory.begin() as session:
        await session.execute(update(CatalogMembershipRow).values(is_active=False))
    event = notice(original)
    await inbox.notify(PROVIDER, event)
    work = await inbox.claim(PROVIDER)
    assert work is not None
    await inbox.apply(work, snapshot(original))
    await inbox.notify(PROVIDER, replace(event, event_id=uuid4().hex, state="closed"))
    late = await inbox.claim(PROVIDER)
    assert late is not None
    await inbox.apply(late, snapshot(original, "closed"))
    async with factory() as session:
        refund = await session.get(RefundRow, (original.tenant_id, original.command.refund_id))
        order = await session.get(OrderRow, (original.tenant_id, original.order_id))
        assert refund is not None and refund.state == "succeeded"
        assert order is not None and order.status == "refunded"
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AfterSaleEventRow)
                .where(AfterSaleEventRow.action == "refund_succeeded")
            )
            == 1
        )


@pytest.mark.parametrize("state", ["processing", "missing", "closed", "abnormal"])
async def test_review_notification_does_not_reopen_original_submit_worker(
    state: Literal["processing", "missing", "closed", "abnormal"],
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, inbox, original = await submitted(factory, service)
    await repo.fail(original, "REFUND_REVIEW_REQUIRED")
    await inbox.notify(PROVIDER, notice(original))
    work = await inbox.claim(PROVIDER)
    assert work is not None
    await inbox.apply(work, snapshot(original, state))
    assert await repo.claim(PROVIDER) is None
    assert (await repo.get(scope(MANAGER), original.case_id)).case.status == "review"


async def test_inbox_expired_lease_and_retries_are_bounded(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, inbox, original = await submitted(factory, service)
    await inbox.notify(PROVIDER, notice(original))
    first = await inbox.claim(PROVIDER)
    assert first is not None
    await inbox_due(factory)
    second = await inbox.claim(PROVIDER)
    assert second is not None and second.refund.lease != first.refund.lease
    await inbox.apply(first, snapshot(original))
    await inbox.fail(first, "REFUND_VERIFICATION_FAILED")
    assert (await repo.get(scope(MANAGER), original.case_id)).case.status == "refund_queued"
    await inbox.fail(second, "REFUND_UNAVAILABLE")
    assert await inbox.claim(PROVIDER) is None
    await inbox_due(factory)
    third = await inbox.claim(PROVIDER)
    assert third is not None
    await inbox.fail(third, "REFUND_UNAVAILABLE")
    await inbox_due(factory)
    assert await inbox.claim(PROVIDER) is None
    async with factory() as session:
        row = await session.scalar(select(RefundNotificationRow))
        assert row is not None and row.state == "failed" and row.attempts == 3


async def test_audit_failure_rolls_back_refund_order_and_inbox(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, inbox, original = await submitted(factory, service)
    await inbox.notify(PROVIDER, notice(original))
    work = await inbox.claim(PROVIDER)
    assert work is not None
    monkeypatch.setattr(
        inbox._aftersales,
        "_event",
        AsyncMock(side_effect=PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")),
    )
    with pytest.raises(PurchaseError):
        await inbox.apply(work, snapshot(original))
    assert (await repo.get(scope(MANAGER), original.case_id)).case.status == "refund_queued"
    async with factory() as session:
        order = await session.get(OrderRow, (original.tenant_id, original.order_id))
        row = await session.scalar(select(RefundNotificationRow))
        assert order is not None and order.status == "refund_pending"
        assert row is not None and row.state == "pending" and row.lease == work.refund.lease


async def test_notification_capacity_does_not_reject_existing_event(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, inbox, original = await submitted(factory, service)
    event = notice(original)
    await inbox.notify(PROVIDER, event)
    for _ in range(99):
        await inbox.notify(PROVIDER, replace(event, event_id=uuid4().hex))
    await inbox.notify(PROVIDER, event)
    with pytest.raises(RefundError):
        await inbox.notify(PROVIDER, replace(event, event_id=uuid4().hex))


async def test_refund_notification_url_is_saved_at_first_queue_and_survives_resume(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, _, created = await requested(factory, service)
    approved_receipt = await repo.action(
        scope(MANAGER),
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(),
            expected_version=1,
            action="approve",
            note="approved",
        ),
        uuid4(),
        PROVIDER,
        True,
        "https://merchant.example/refund-notify",
    )
    work = await repo.claim(PROVIDER)
    assert work is not None and work.command.notify_url == "https://merchant.example/refund-notify"
    await repo.fail(work, "REFUND_REVIEW_REQUIRED")
    detail = await repo.get(scope(MANAGER), approved_receipt.case_id)
    await repo.action(
        scope(MANAGER),
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(),
            expected_version=detail.case.version,
            action="resume_refund",
            note="resume",
        ),
        uuid4(),
        PROVIDER,
        True,
        "https://rotated.example/refund-notify",
    )
    resumed = await repo.claim(PROVIDER)
    assert resumed is not None and resumed.command == work.command


@pytest.mark.parametrize("state", ["missing", "processing", "succeeded", "closed"])
async def test_order_lock_wait_cannot_apply_an_expired_notification_lease(
    state: Literal["missing", "processing", "succeeded", "closed"],
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, inbox, original = await submitted(factory, service)
    await inbox.notify(PROVIDER, notice(original))
    work = await inbox.claim(PROVIDER)
    assert work is not None
    async with factory.begin() as session:
        await session.execute(
            update(RefundNotificationRow).values(
                lease_until=func.clock_timestamp() + timedelta(seconds=0.5),
            )
        )
    entered = asyncio.Event()
    bound = inbox._aftersales._bound

    async def blocked_bound(
        session: AsyncSession,
        checkout: CheckoutRow,
        payment: PaymentRow,
        case: AfterSaleRow,
        refund: RefundRow,
        *,
        allow_review: bool = False,
    ) -> OrderRow | None:
        entered.set()
        return await bound(session, checkout, payment, case, refund, allow_review=allow_review)

    monkeypatch.setattr(inbox._aftersales, "_bound", blocked_bound)
    async with factory.begin() as session:
        await session.get(OrderRow, (original.tenant_id, original.order_id), with_for_update=True)
        task = asyncio.create_task(inbox.apply(work, snapshot(original, state)))
        await asyncio.wait_for(entered.wait(), timeout=1)
        await asyncio.sleep(0.6)
    with pytest.raises(RefundError):
        await task
    assert (await repo.get(scope(MANAGER), original.case_id)).case.status == "refund_queued"
    async with factory() as session:
        row = await session.scalar(select(RefundNotificationRow))
        assert row is not None and row.lease == work.refund.lease and row.failure_code is None


@pytest.mark.parametrize("mismatch", ["provider", "actor", "case", "order", "command", "id"])
async def test_forged_notification_work_cannot_change_business_or_consume_lease(
    mismatch: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, inbox, original = await submitted(factory, service)
    await inbox.notify(PROVIDER, notice(original))
    work = await inbox.claim(PROVIDER)
    assert work is not None
    forged = work
    if mismatch == "provider":
        forged = replace(work, provider_key="foreign")
    elif mismatch == "id":
        forged = replace(work, notification_id=uuid4())
    else:
        refund = work.refund
        if mismatch == "actor":
            refund = replace(refund, actor=replace(refund.actor, subject="forged"))
        elif mismatch == "case":
            refund = replace(refund, case_id=uuid4())
        elif mismatch == "order":
            refund = replace(refund, order_id=uuid4())
        elif mismatch == "command":
            refund = replace(
                refund, command=replace(refund.command, notify_url="https://forged.test")
            )
        forged = replace(work, refund=refund)
    await inbox.apply(forged, snapshot(original))
    await inbox.fail(forged, "REFUND_UNAVAILABLE")
    assert (await repo.get(scope(MANAGER), original.case_id)).case.status == "refund_queued"
    await inbox.apply(work, snapshot(original))
    assert (await repo.get(scope(MANAGER), original.case_id)).case.status == "refunded"


async def test_parallel_claim_issues_only_one_lease(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, inbox, original = await submitted(factory, service)
    await inbox.notify(PROVIDER, notice(original))
    claims = await asyncio.gather(*(inbox.claim(PROVIDER) for _ in range(5)))
    assert sum(work is not None for work in claims) == 1


async def test_tenant_inbox_capacity_applies_across_refunds(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, inbox, original = await submitted(factory, service)
    event = notice(original)
    await inbox.notify(PROVIDER, event)
    purchases = PostgresPurchasingRepository(factory)
    who = scope(MANAGER)
    order = await purchases.order(who, original.order_id)
    cart = await purchases.cart(who)
    cart = await purchases.change_cart(
        who,
        CartChange(
            client_request_id=uuid4(),
            expected_version=cart.version,
            product_id=order.items[0].product_id,
            quantity=1,
        ),
        uuid4(),
    )
    second_order = await purchases.checkout(
        who,
        CheckoutInput(
            client_request_id=uuid4(),
            cart_version=cart.version,
            quote_digest=cart.quote_digest,
            shipping=address(),
        ),
        uuid4(),
    )
    payments = PostgresPaymentRepository(factory)
    await payments.start(who, second_order.order_id, uuid4(), PROVIDER)
    payment_work = await payments.claim(PROVIDER)
    assert payment_work is not None
    await payments.apply(
        payment_work,
        ProviderSnapshot(
            "paid",
            payment_work.command.trade_no,
            second_order.total_amount_minor,
            "CNY",
            "second-tx",
        ),
    )
    repo = PostgresAfterSaleRepository(factory)
    case = await repo.create(
        who,
        second_order.order_id,
        AfterSaleInput(
            client_request_id=uuid4(),
            reason="second order refund",
        ),
        uuid4(),
        PROVIDER,
    )
    await repo.action(
        who,
        case.case_id,
        AfterSaleAction(
            client_request_id=uuid4(),
            expected_version=1,
            action="approve",
            note="approved",
        ),
        uuid4(),
        PROVIDER,
        True,
    )
    second = await repo.claim(PROVIDER)
    assert second is not None and await repo.mark_submitted(second)
    async with factory.begin() as session:
        await session.execute(
            text("""
            INSERT INTO refund_notifications
                (tenant_id, id, refund_id, provider_key, event_id, digest, hint,
                 channel_refund_id, state, attempts, next_attempt_at, created_at, updated_at)
            SELECT :tenant, gen_random_uuid(), :refund, :provider, 'seed-' || n,
                repeat('b', 64), 'succeeded', 'channel-refund', 'done', 1,
                now(), now(), now()
            FROM generate_series(1, 99999) AS n
        """),
            {
                "tenant": original.tenant_id,
                "refund": original.command.refund_id,
                "provider": PROVIDER,
            },
        )
    await inbox.notify(PROVIDER, event)
    with pytest.raises(RefundError) as error:
        await inbox.notify(PROVIDER, notice(second))
    assert error.value.code == "REFUND_UNAVAILABLE"
