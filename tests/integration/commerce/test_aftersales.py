import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import (
    AfterSaleAction,
    AfterSaleInput,
    AfterSaleReceipt,
    RefundError,
    RefundSnapshot,
)
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.fulfillment import DispatchInput, ReceiveInput
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseOrder, scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import (
    AfterSaleRow,
    RefundRow,
)
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    OrderRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import (
    InventoryEventRow,
    InventoryRow,
    PurchaseReceiptRow,
)
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_payments import PROVIDER
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_order_aftersale_reference_survives_fresh_reads_and_is_private(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    who = scope(MANAGER)
    assert (await purchases.order(who, order.order_id)).aftersale is None
    repo = PostgresAfterSaleRepository(factory)
    created = await repo.create(
        who,
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="整单退货"),
        uuid4(),
        PROVIDER,
    )
    current = await purchases.order(who, order.order_id)
    assert current.status == "paid"  # Payment/fulfilment facts are unchanged.
    assert current.aftersale is not None
    assert current.aftersale.case_id == created.case_id
    assert current.aftersale.status == "requested"
    assert set(current.aftersale.model_dump()) == {
        "case_id", "status", "version", "created_at", "cancelled_before_dispatch"
    }
    assert current.aftersale.cancelled_before_dispatch is False
    assert (await purchases.orders(who)).items[0].aftersale == current.aftersale
    for wrong in (scope(FOREIGN), scope(EDITOR), replace(who, subject="another")):
        with pytest.raises(PurchaseError):
            await purchases.order(wrong, order.order_id)
        assert not (await purchases.orders(wrong)).items
    await repo.action(
        who,
        created.case_id,
        AfterSaleAction(client_request_id=uuid4(), expected_version=1, action="withdraw"),
        uuid4(),
        PROVIDER,
        False,
    )
    withdrawn = await purchases.order(who, order.order_id)
    assert withdrawn.aftersale is not None and withdrawn.aftersale.status == "withdrawn"
    second = await repo.create(
        who,
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="核对后的原因"),
        uuid4(),
        PROVIDER,
    )
    latest = (await purchases.order(who, order.order_id)).aftersale
    listed = (await purchases.orders(who)).items[0].aftersale
    assert latest is not None and latest.case_id == second.case_id
    assert listed is not None and listed.case_id == second.case_id
    async with factory() as session:
        stored = (await session.scalars(select(PurchaseReceiptRow))).all()
        assert stored and all("aftersale" not in receipt.result for receipt in stored)


async def test_concurrent_different_requests_cannot_duplicate_an_order_aftersale(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo, who = PostgresAfterSaleRepository(factory), scope(MANAGER)
    results = await asyncio.gather(
        *(
            repo.create(
                who,
                order.order_id,
                AfterSaleInput(client_request_id=uuid4(), reason="同单"),
                uuid4(),
                PROVIDER,
            )
            for _ in range(2)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(result, AfterSaleReceipt) for result in results) == 1
    assert sum(isinstance(result, PurchaseError) for result in results) == 1
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(AfterSaleRow)) == 1


async def test_full_refund_receipt_inventory_and_dispatch_freeze(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    purchases, order, product_id = await paid_order(factory, service)
    repo = PostgresAfterSaleRepository(factory)
    who = scope(MANAGER)
    before = await purchases.inventory(who, product_id)
    body = AfterSaleInput(client_request_id=uuid4(), reason="整单退货")
    created = await repo.create(who, order.order_id, body, uuid4(), PROVIDER)
    with pytest.raises(PurchaseError):
        await PostgresFulfillmentRepository(factory).dispatch(
            who,
            order.order_id,
            DispatchInput(client_request_id=uuid4(), carrier="顺丰", tracking_number="SF1"),
            uuid4(),
        )
    approved = await repo.action(
        who,
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(), expected_version=1, action="approve", note="同意"
        ),
        uuid4(),
        PROVIDER,
        True,
    )
    assert approved.result.case.status == "refund_queued"
    after = await purchases.inventory(who, product_id)
    assert after.on_hand == before.on_hand + sum(x.quantity for x in order.items)
    work = await repo.claim(PROVIDER)
    assert work is not None
    assert await repo.mark_submitted(work)
    cmd = work.command
    await repo.apply(
        work,
        RefundSnapshot(
            "succeeded",
            cmd.refund_no,
            cmd.trade_no,
            cmd.total_minor,
            cmd.refund_minor,
            cmd.currency,
            cmd.transaction_id,
            "channel-refund",
        ),
    )
    assert (await repo.get(who, created.case_id)).case.status == "refunded"
    assert (await purchases.order(who, order.order_id)).status == "refunded"
    assert await repo.receipt(who, body.client_request_id) == created
    assert await repo.create(who, order.order_id, body, uuid4(), None) == created
    assert await purchases.inventory(who, product_id) == after


async def requested(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> tuple[PostgresAfterSaleRepository, PurchaseOrder, AfterSaleReceipt]:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresAfterSaleRepository(factory)
    created = await repo.create(
        scope(MANAGER),
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="private reason"),
        uuid4(),
        PROVIDER,
    )
    return repo, order, created


async def test_aftersale_public_preview_keeps_purchased_names_and_uses_published_photos(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, order, created = await requested(factory, service)
    line, image = order.items[0], {"asset_id": str(uuid4()), "alt": "Published product photo"}
    async with factory.begin() as session:
        product = await session.get(ProductRow, (MANAGER.tenant_id, line.product_id))
        assert product is not None
        product.images = [image]
        product.name = "Current catalog name differs from purchased name"
    page = await repo.list(scope(MANAGER))
    preview = page.items[0].products[0]
    assert (preview.product_id, preview.name, preview.quantity) == (
        line.product_id,
        line.name,
        line.quantity,
    )
    assert preview.model_dump(mode="json")["images"] == [image]
    assert "private reason" not in page.model_dump_json()
    detail = await repo.get(scope(MANAGER), created.case_id)
    assert detail.case.products[0] == preview
    async with factory.begin() as session:
        product = await session.get(ProductRow, (MANAGER.tenant_id, line.product_id))
        assert product is not None
        product.is_active = False
    assert (await repo.list(scope(MANAGER))).items[0].products[0].images == ()
    assert (await repo.get(scope(MANAGER), created.case_id)).case.items == order.items


@pytest.mark.parametrize("merchant", [False, True])
async def test_aftersale_newest_first_with_stable_scoped_pagination(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    merchant: bool,
) -> None:
    repo, _, created = await requested(factory, service)
    who = scope(MANAGER)
    start = datetime(2026, 10, 15, tzinfo=UTC)
    async with factory.begin() as session:
        original = await session.get(AfterSaleRow, (who.tenant_id, created.case_id))
        assert original is not None
        template = {
            column.name: getattr(original, column.name) for column in AfterSaleRow.__table__.columns
        }
        original.status = "withdrawn"
        original.created_at = start - timedelta(seconds=1)
        original.updated_at = start + timedelta(days=1)
        expected = [(original.created_at, original.id)]
        for index in range(24):
            timestamp, case_id = start + timedelta(seconds=index // 3), UUID(int=1000 - index)
            session.add(
                AfterSaleRow(
                    **{
                        **template,
                        "id": case_id,
                        "status": "withdrawn",
                        "created_at": timestamp,
                        "updated_at": timestamp,
                    }
                )
            )
            expected.append((timestamp, case_id))
    ordered = [case_id for _, case_id in sorted(expected, reverse=True)]
    first = await repo.list(who, merchant)
    assert [item.case_id for item in first.items] == ordered[:20]
    assert first.has_more and first.next_cursor == ordered[19]

    # A newly submitted case appears on refresh, without shifting a page already being read.
    newest_id, newest_time = UUID(int=1), start + timedelta(minutes=1)
    async with factory.begin() as session:
        session.add(
            AfterSaleRow(
                **{
                    **template,
                    "id": newest_id,
                    "status": "withdrawn",
                    "created_at": newest_time,
                    "updated_at": newest_time,
                }
            )
        )
    second = await repo.list(who, merchant, first.next_cursor)
    assert [item.case_id for item in second.items] == ordered[20:]
    assert not second.has_more and second.next_cursor is None
    assert (await repo.list(who, merchant)).items[0].case_id == newest_id
    assert not (await repo.list(who, merchant, uuid4())).items
    assert not (await repo.list(scope(FOREIGN), merchant, first.next_cursor)).items
    if not merchant:
        assert not (
            await repo.list(replace(who, subject="different"), False, first.next_cursor)
        ).items


async def approved(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> tuple[PostgresAfterSaleRepository, PurchaseOrder, AfterSaleReceipt]:
    repo, order, created = await requested(factory, service)
    result = await repo.action(
        scope(MANAGER),
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(),
            expected_version=1,
            action="approve",
            note="private merchant note",
        ),
        uuid4(),
        PROVIDER,
        True,
    )
    return repo, order, result


async def due(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory.begin() as session:
        await session.execute(
            update(RefundRow).values(next_attempt_at=func.now() - timedelta(seconds=1))
        )


@pytest.mark.parametrize("identity", ["foreign", "customer", "subject", "editor", "revoked"])
async def test_aftersale_complete_identity_and_current_manager(
    identity: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    repo, order, created = await requested(factory, service)
    who = (
        scope(FOREIGN)
        if identity == "foreign"
        else scope(EDITOR)
        if identity in ("customer", "editor")
        else replace(scope(MANAGER), subject="different")
        if identity == "subject"
        else scope(MANAGER)
    )
    if identity == "revoked":
        async with factory.begin() as session:
            await session.execute(
                update(CatalogMembershipRow)
                .where(
                    CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                    CatalogMembershipRow.customer_id == MANAGER.customer_id,
                )
                .values(is_active=False)
            )
    if identity not in ("revoked", "editor"):
        with pytest.raises(PurchaseError):
            await repo.get(who, created.case_id)
        assert not (await repo.list(who)).items
        with pytest.raises(PurchaseError):
            await repo.receipt(who, created.client_request_id)
        with pytest.raises(PurchaseError):
            await repo.create(
                who,
                order.order_id,
                AfterSaleInput(client_request_id=uuid4(), reason="x"),
                uuid4(),
                PROVIDER,
            )
    with pytest.raises(PurchaseError):
        await repo.action(
            who,
            created.case_id,
            AfterSaleAction(
                client_request_id=uuid4(), expected_version=1, action="approve", note="x"
            ),
            uuid4(),
            PROVIDER,
            True,
        )
    assert (await repo.get(scope(MANAGER), created.case_id)).case.status == "requested"


@pytest.mark.parametrize("action", ["withdraw", "reject"])
async def test_case_release_and_immutable_receipts(
    action: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    repo, order, created = await requested(factory, service)
    command = AfterSaleAction.model_validate(
        dict(
            client_request_id=uuid4(),
            expected_version=1,
            action=action,
            **({"note": "rejected"} if action == "reject" else {}),
        )
    )
    closed = await repo.action(
        scope(MANAGER), created.case_id, command, uuid4(), None, action == "reject"
    )
    assert closed.result.case.status in ("withdrawn", "rejected")
    assert await repo.receipt(scope(MANAGER), created.client_request_id) == created
    assert (
        await repo.action(
            scope(MANAGER), created.case_id, command, uuid4(), None, action == "reject"
        )
        == closed
    )
    assert (
        await repo.create(
            scope(MANAGER),
            order.order_id,
            AfterSaleInput(client_request_id=uuid4(), reason="again"),
            uuid4(),
            PROVIDER,
        )
    ).case_id != created.case_id


@pytest.mark.parametrize("restock", [True, False])
async def test_return_required_shipping_and_acceptance(
    restock: bool, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    purchases, order, product = await paid_order(factory, service)
    who = scope(MANAGER)
    fulfillment = PostgresFulfillmentRepository(factory)
    shipping = await fulfillment.dispatch(
        who,
        order.order_id,
        DispatchInput(client_request_id=uuid4(), carrier="carrier", tracking_number="ORIGINAL1"),
        uuid4(),
    )
    assert shipping.shipment is not None
    repo = PostgresAfterSaleRepository(factory)
    created = await repo.create(
        who,
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="return"),
        uuid4(),
        PROVIDER,
    )
    assert created.result.case.return_required
    before = await purchases.inventory(who, product)
    with pytest.raises(PurchaseError):
        await fulfillment.receive(
            who,
            order.order_id,
            ReceiveInput(client_request_id=uuid4(), shipment_id=shipping.shipment.shipment_id),
            uuid4(),
        )
    approval = AfterSaleAction(
        client_request_id=uuid4(),
        expected_version=1,
        action="approve",
        note="accept",
        return_instructions="PRIVATE ADDRESS",
    )
    required = await repo.action(who, created.case_id, approval, uuid4(), PROVIDER, True)
    assert (
        required.result.case.status == "return_required" and required.result.case.refund_id is None
    )
    assert "PRIVATE" not in (await repo.list(who, True)).model_dump_json()
    sent = await repo.action(
        who,
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(),
            expected_version=2,
            action="ship_return",
            carrier="carrier",
            tracking_no="RETURN1",
        ),
        uuid4(),
        None,
    )
    assert sent.result.case.status == "return_in_transit"
    with pytest.raises(PurchaseError):
        await repo.action(
            who,
            created.case_id,
            AfterSaleAction(client_request_id=uuid4(), expected_version=3, action="withdraw"),
            uuid4(),
            None,
        )
    accepted = await repo.action(
        who,
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(),
            expected_version=3,
            action="accept_return",
            note="received",
            restock=restock,
        ),
        uuid4(),
        PROVIDER,
        True,
    )
    assert accepted.result.case.status == "refund_queued"
    assert accepted.result.case.restocked is restock
    after = await purchases.inventory(who, product)
    assert after.on_hand == before.on_hand + (
        sum(i.quantity for i in order.items) if restock else 0
    )
    assert await repo.action(who, created.case_id, approval, uuid4(), None, True) == required


@pytest.mark.parametrize("when", ["before_claim", "before_submit", "after_submit"])
async def test_refund_revocation_keeps_existing_financial_responsibility(
    when: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    repo, _, result = await approved(factory, service)
    work = None if when == "before_claim" else await repo.claim(PROVIDER)
    if when == "after_submit":
        assert work is not None and await repo.mark_submitted(work)
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
            )
            .values(is_active=False)
        )
    if when == "before_claim":
        assert await repo.claim(PROVIDER) is None
    elif when == "before_submit":
        assert work is not None and not await repo.mark_submitted(work)
    else:
        assert work is not None
        cmd = work.command
        await repo.apply(
            work,
            RefundSnapshot(
                "succeeded",
                cmd.refund_no,
                cmd.trade_no,
                cmd.total_minor,
                cmd.refund_minor,
                cmd.currency,
                cmd.transaction_id,
                "success-after-revoked",
            ),
        )
    assert (await repo.get(scope(MANAGER), result.case_id)).case.status == (
        "refunded" if when == "after_submit" else "review"
    )
    with pytest.raises(PurchaseError):
        await repo.receipt(scope(MANAGER), result.client_request_id)


async def test_unknown_result_same_refund_retries_review_and_resume(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    repo, _, approved_result = await approved(factory, service)
    for attempt in range(3):
        work = await repo.claim(PROVIDER)
        assert work is not None and work.command.refund_id == approved_result.result.case.refund_id
        assert await repo.mark_submitted(work)
        await repo.fail(work, "REFUND_UNAVAILABLE")
        view = (await repo.get(scope(MANAGER), approved_result.case_id)).case
        assert view.status == ("review" if attempt == 2 else "refund_queued")
        await due(factory)
    assert await repo.claim(PROVIDER) is None
    resumed = await repo.action(
        scope(MANAGER),
        view.case_id,
        AfterSaleAction(
            client_request_id=uuid4(),
            expected_version=view.version,
            action="resume_refund",
            note="query original refund again",
        ),
        uuid4(),
        PROVIDER,
        True,
    )
    assert resumed.result.case.refund_id == approved_result.result.case.refund_id
    work = await repo.claim(PROVIDER)
    assert work is not None and work.submitted
    assert await repo.mark_submitted(work)
    cmd = work.command
    await repo.apply(
        work,
        RefundSnapshot(
            "succeeded",
            cmd.refund_no,
            cmd.trade_no,
            cmd.total_minor,
            cmd.refund_minor,
            cmd.currency,
            cmd.transaction_id,
            "recovered",
        ),
    )
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(InventoryEventRow)
                .where(InventoryEventRow.operation == "return")
            )
            == 1
        )
    assert await repo.receipt(scope(MANAGER), approved_result.client_request_id) == approved_result


async def test_refund_expired_lease_cannot_apply_or_submit(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    repo, _, result = await approved(factory, service)
    old = await repo.claim(PROVIDER)
    assert old is not None
    async with factory.begin() as session:
        await session.execute(
            update(RefundRow).values(lease_until=func.now() - timedelta(seconds=1))
        )
    assert not await repo.mark_submitted(old)
    current = await repo.claim(PROVIDER)
    assert current is not None and current.lease != old.lease
    cmd = old.command
    await repo.apply(
        old,
        RefundSnapshot(
            "succeeded",
            cmd.refund_no,
            cmd.trade_no,
            cmd.total_minor,
            cmd.refund_minor,
            cmd.currency,
            cmd.transaction_id,
            "stale",
        ),
    )
    await repo.fail(old, "REFUND_VERIFICATION_FAILED")
    assert (await repo.get(scope(MANAGER), result.case_id)).case.status == "refund_queued"
    assert await repo.mark_submitted(current)


@pytest.mark.parametrize(
    "mismatch",
    [
        "refund_no",
        "trade_no",
        "transaction_id",
        "total_minor",
        "refund_minor",
        "currency",
        "missing_channel",
        "closed",
        "abnormal",
    ],
)
async def test_refund_channel_result_must_match_original(
    mismatch: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    repo, _, result = await approved(factory, service)
    work = await repo.claim(PROVIDER)
    assert work is not None and await repo.mark_submitted(work)
    cmd = work.command
    snapshot = RefundSnapshot(
        "succeeded",
        cmd.refund_no,
        cmd.trade_no,
        cmd.total_minor,
        cmd.refund_minor,
        cmd.currency,
        cmd.transaction_id,
        "channel",
    )
    if mismatch in ("closed", "abnormal"):
        snapshot = replace(snapshot, state="closed" if mismatch == "closed" else "abnormal")
    elif mismatch == "missing_channel":
        snapshot = replace(snapshot, channel_refund_id=None)
    elif mismatch == "total_minor":
        snapshot = replace(snapshot, total_minor=cmd.total_minor + 1)
    elif mismatch == "refund_minor":
        snapshot = replace(snapshot, refund_minor=cmd.refund_minor + 1)
    elif mismatch == "currency":
        snapshot = replace(snapshot, currency="USD")
    elif mismatch == "trade_no":
        snapshot = replace(snapshot, trade_no=uuid4().hex)
    elif mismatch == "refund_no":
        snapshot = replace(snapshot, refund_no=uuid4().hex)
    else:
        snapshot = replace(snapshot, transaction_id="different")
    await repo.apply(work, snapshot)
    view = (await repo.get(scope(MANAGER), result.case_id)).case
    assert view.status == "review" and view.order_status == "refund_pending"
    assert view.refund_state == "review"


@pytest.mark.parametrize(
    "case",
    ["version", "provider", "amount", "subject", "overflow", "audit_failure", "order_status"],
)
async def test_approval_rejects_inconsistent_state_and_rolls_back(
    case: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _, created = await requested(factory, service)
    if case in ("amount", "subject", "overflow", "order_status"):
        async with factory.begin() as session:
            if case == "amount":
                await session.execute(update(OrderRow).values(total_amount_minor=101))
            elif case == "order_status":
                await session.execute(update(OrderRow).values(status="cancelled"))
            elif case == "subject":
                await session.execute(update(PaymentRow).values(actor_subject="other-subject"))
            else:
                await session.execute(update(InventoryRow).values(on_hand=1_000_000_000))
    if case == "audit_failure":

        async def failed(*args: object, **kwargs: object) -> None:
            raise OSError("private database failure")

        monkeypatch.setattr(repo, "_event", failed)
    with pytest.raises((PurchaseError, RefundError)):
        await repo.action(
            scope(MANAGER),
            created.case_id,
            AfterSaleAction(
                client_request_id=uuid4(),
                expected_version=99 if case == "version" else 1,
                action="approve",
                note="approve",
            ),
            uuid4(),
            "different" if case == "provider" else PROVIDER,
            True,
        )
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 0
        assert (
            await session.scalar(
                select(func.count())
                .select_from(InventoryEventRow)
                .where(InventoryEventRow.operation == "return")
            )
            == 0
        )
        row = await session.get(AfterSaleRow, (MANAGER.tenant_id, created.case_id))
        assert row is not None and row.status == "requested" and row.version == 1


async def test_concurrent_create_and_approve_have_one_effect(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    who = scope(MANAGER)
    repo = PostgresAfterSaleRepository(factory)
    body = AfterSaleInput(client_request_id=uuid4(), reason="request")
    results = await asyncio.gather(
        *(repo.create(who, order.order_id, body, uuid4(), PROVIDER) for _ in range(2))
    )
    assert results[0] == results[1]
    command = AfterSaleAction(
        client_request_id=uuid4(), expected_version=1, action="approve", note="approved"
    )
    approvals = await asyncio.gather(
        *(repo.action(who, results[0].case_id, command, uuid4(), PROVIDER, True) for _ in range(2))
    )
    assert approvals[0] == approvals[1]
    works = await asyncio.gather(repo.claim(PROVIDER), repo.claim(PROVIDER))
    assert sum(w is not None for w in works) == 1
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(InventoryEventRow)
                .where(InventoryEventRow.operation == "return")
            )
            == 1
        )


async def test_processing_backoff_and_paid_fact_survive_late_payment(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    repo, _, result = await approved(factory, service)
    work = await repo.claim(PROVIDER)
    assert work is not None and await repo.mark_submitted(work)
    cmd = work.command
    await repo.apply(
        work,
        RefundSnapshot(
            "processing",
            cmd.refund_no,
            cmd.trade_no,
            cmd.total_minor,
            cmd.refund_minor,
            cmd.currency,
            cmd.transaction_id,
            "processing",
        ),
    )
    assert await repo.claim(PROVIDER) is None
    view = (await repo.get(scope(MANAGER), result.case_id)).case
    assert view.status == "refund_processing" and view.order_status == "refund_pending"
    async with factory() as session:
        row = await session.get(RefundRow, (MANAGER.tenant_id, cmd.refund_id))
        assert row is not None and (row.next_attempt_at - row.updated_at).total_seconds() >= 60
        payment = await session.get(PaymentRow, (MANAGER.tenant_id, cmd.payment_id))
        assert payment is not None and payment.state == "paid"


async def test_events_never_exceed_case_timestamp(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresAfterSaleRepository(factory)
    clock = repo._db._clock

    async def slower_clock(session: AsyncSession) -> datetime:
        await asyncio.sleep(0.003)
        return await clock(session)

    monkeypatch.setattr(repo._db, "_clock", slower_clock)
    who = scope(MANAGER)
    created = await repo.create(
        who,
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="test"),
        uuid4(),
        PROVIDER,
    )
    approved_result = await repo.action(
        who,
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(), expected_version=1, action="approve", note="accepted"
        ),
        uuid4(),
        PROVIDER,
        True,
    )
    work = await repo.claim(PROVIDER)
    assert work is not None and await repo.mark_submitted(work)
    cmd = work.command
    await repo.apply(
        work,
        RefundSnapshot(
            "processing",
            cmd.refund_no,
            cmd.trade_no,
            cmd.total_minor,
            cmd.refund_minor,
            cmd.currency,
            cmd.transaction_id,
            "timestamp",
        ),
    )
    for result in (created.result, approved_result.result, await repo.get(who, created.case_id)):
        assert all(event.occurred_at <= result.case.updated_at for event in result.events)
        assert all(event.occurred_at >= result.case.created_at for event in result.events)


async def test_different_requests_cannot_dispatch_while_case_active(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    who = scope(MANAGER)
    repo = PostgresAfterSaleRepository(factory)
    fulfillment = PostgresFulfillmentRepository(factory)

    async def apply_case() -> AfterSaleReceipt:
        return await repo.create(
            who,
            order.order_id,
            AfterSaleInput(client_request_id=uuid4(), reason="return"),
            uuid4(),
            PROVIDER,
        )

    async def dispatch_order() -> object:
        try:
            return await fulfillment.dispatch(
                who,
                order.order_id,
                DispatchInput(client_request_id=uuid4(), carrier="carrier", tracking_number="RACE"),
                uuid4(),
            )
        except PurchaseError as error:
            return error.code

    case_result, dispatch_result = await asyncio.gather(apply_case(), dispatch_order())
    # Whichever owns checkout first decides whether this is an unshipped refund or return.
    case = (await repo.get(who, case_result.case_id)).case
    assert case.return_required is (dispatch_result != "ORDER_STATE_CONFLICT")
    with pytest.raises(PurchaseError):
        await fulfillment.dispatch(
            who,
            order.order_id,
            DispatchInput(client_request_id=uuid4(), carrier="carrier", tracking_number="RACE2"),
            uuid4(),
        )


async def test_case_capacity_and_request_fingerprint_conflicts(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    who = scope(MANAGER)
    repo = PostgresAfterSaleRepository(factory)
    for _ in range(20):
        body = AfterSaleInput(client_request_id=uuid4(), reason="request")
        created = await repo.create(who, order.order_id, body, uuid4(), PROVIDER)
        with pytest.raises(PurchaseError) as conflict:
            await repo.create(
                who,
                order.order_id,
                body.model_copy(update={"reason": "changed"}),
                uuid4(),
                PROVIDER,
            )
        assert conflict.value.code == "PURCHASE_CONFLICT"
        await repo.action(
            who,
            created.case_id,
            AfterSaleAction(client_request_id=uuid4(), expected_version=1, action="withdraw"),
            uuid4(),
            None,
        )
    with pytest.raises(PurchaseError) as capacity:
        await repo.create(
            who,
            order.order_id,
            AfterSaleInput(client_request_id=uuid4(), reason="request"),
            uuid4(),
            PROVIDER,
        )
    assert capacity.value.code == "PURCHASE_CAPACITY"


async def test_refund_states_survive_legacy_tools_late_payment_and_stale_proposal(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalInput
    from ecommerce_agent.commerce.payments import PaymentNotification
    from ecommerce_agent.infrastructure.database.dispatch_proposals import (
        PostgresDispatchProposalRepository,
    )
    from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
    from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
    from ecommerce_agent.modules.ordering.adapters.sqlalchemy_repository import (
        SqlAlchemyOrderQueryRepository,
    )
    from ecommerce_agent.presentation.models import OrderStatusData
    from ecommerce_agent.tools.schemas.order_status import GetOrderStatusOutput

    _, order, product = await paid_order(factory, service)
    who = scope(MANAGER)
    proposals = PostgresDispatchProposalRepository(factory)
    proposal = await proposals.propose(
        who,
        uuid4(),
        uuid4(),
        DispatchProposalInput(order_id=order.order_id, carrier="carrier", tracking_number="STALE1"),
    )
    repo = PostgresAfterSaleRepository(factory)
    created = await repo.create(
        who,
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="return"),
        uuid4(),
        PROVIDER,
    )
    assert (await proposals.confirm(who, proposal.proposal_id, proposal.digest)).status == "stale"
    result = await repo.action(
        who,
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(), expected_version=1, action="approve", note="approved"
        ),
        uuid4(),
        PROVIDER,
        True,
    )
    work = await repo.claim(PROVIDER)
    assert work is not None and await repo.mark_submitted(work)
    cmd = work.command
    for expected in ("refund_pending", "refunded"):
        if expected == "refunded":
            await repo.apply(
                work,
                RefundSnapshot(
                    "succeeded",
                    cmd.refund_no,
                    cmd.trade_no,
                    cmd.total_minor,
                    cmd.refund_minor,
                    cmd.currency,
                    cmd.transaction_id,
                    "legacy",
                ),
            )
        assert await PostgresPaymentRepository(factory).notify(
            PROVIDER,
            PaymentNotification(
                uuid4().hex,
                cmd.trade_no,
                cmd.transaction_id,
                cmd.total_minor,
                cmd.currency,
                "a" * 64,
            ),
        )
        view = await SqlAlchemyOrderQueryRepository(factory).get_status_for_customer(
            who.tenant_id, who.customer_id, order.order_no, subject=who.subject
        )
        assert view is not None and view.status == expected
        presentation = OrderStatusData.model_validate(
            GetOrderStatusOutput.from_view(view).model_dump(mode="json")
        )
        assert presentation.status == expected
        assert (
            await PostgresFulfillmentRepository(factory).detail(who, order.order_id)
        ).order.status == expected
        events = await PostgresPurchasingRepository(factory).inventory_events(who, product)
        assert sum(event.operation == "return" for event in events) == 1
        async with factory() as session:
            payment = await session.get(PaymentRow, (who.tenant_id, cmd.payment_id))
            assert payment is not None and payment.state == "paid"
    assert await repo.receipt(who, result.client_request_id) == result
