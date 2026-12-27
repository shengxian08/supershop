"""Real PostgreSQL guarantees for durable query-only refund reviews."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Any, Literal, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Table, event, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import RefundError, RefundWork
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.commerce.refund_reviews import SubmitRefundRecheck
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import (
    AfterSaleEventRow,
    AfterSaleRow,
    RefundRow,
)
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    OrderRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow, InventoryEventRow
from ecommerce_agent.infrastructure.database.refund_notification_models import RefundNotificationRow
from ecommerce_agent.infrastructure.database.refund_notifications import (
    PostgresRefundNotificationRepository,
)
from ecommerce_agent.infrastructure.database.refund_review_models import RefundRecheckRow
from ecommerce_agent.infrastructure.database.refund_reviews import PostgresRefundReviewRepository
from tests.integration.commerce.test_payments import PROVIDER
from tests.integration.commerce.test_refund_notifications import notice, snapshot, submitted
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def setup_review(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> tuple[
    PostgresAfterSaleRepository,
    PostgresRefundNotificationRepository,
    RefundWork,
    PostgresRefundReviewRepository,
    SubmitRefundRecheck,
]:
    original, inbox, work = await submitted(factory, service)
    await original.fail(work, "REFUND_REVIEW_REQUIRED")
    repo = PostgresRefundReviewRepository(factory)
    body = SubmitRefundRecheck(client_request_id=uuid4(), reason="  查  原退款 ")
    return original, inbox, work, repo, body


@pytest.mark.parametrize("visibility", ["published", "unpublished", "archived"])
async def test_refund_products_preserve_order_snapshot_and_use_only_own_published_photos(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    visibility: str,
) -> None:
    _, _, work, repo, _ = await setup_review(factory, service)
    image_id, foreign_image_id = uuid4(), uuid4()
    async with factory.begin() as session:
        case = (await repo._locks(session, work.tenant_id, work.command.refund_id))[2]
        line = case.items[0]
        product_id = UUID(str(line["product_id"]))
        product = await session.get(ProductRow, (work.tenant_id, product_id))
        assert product is not None
        foreign_values = {
            column.name: getattr(product, column.name) for column in ProductRow.__table__.columns
        }
        session.add(ProductRow(**{
            **foreign_values,
            "tenant_id": FOREIGN.tenant_id,
            "images": [{"asset_id": str(foreign_image_id), "alt": "Other tenant image"}],
        }))
        product.images = [{"asset_id": str(image_id), "alt": "Refund product photo"}]
        product.name = "Current catalog title"
        product.is_active = visibility == "published"
        if visibility == "archived":
            product.archived_at = product.updated_at
    page = await repo.list(scope(MANAGER), PROVIDER)
    detail = await repo.get(scope(MANAGER), work.command.refund_id, PROVIDER)
    assert len(page.items) == 1
    assert page.items[0].products == detail.refund.products
    item = detail.refund.products[0]
    assert (item.product_id, item.sku, item.name, item.quantity) == (
        product_id, line["sku"], line["name"], line["quantity"],
    )
    assert [image.asset_id for image in item.images] == (
        [image_id] if visibility == "published" else []
    )
    assert str(foreign_image_id) not in detail.model_dump_json()
    assert detail.refund.amount_minor == work.command.refund_minor


async def test_durable_idempotency_scope_and_query_success(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    original, _, work, repo, body = await setup_review(factory, service)
    result = await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    assert result.status == "queued" and result.reason == "查 原退款"
    assert await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), None) == result
    with pytest.raises(PurchaseError, match=r"Commerce|Purchase|operation"):
        await repo.submit(
            scope(MANAGER),
            work.command.refund_id,
            body.model_copy(update={"reason": "different"}),
            uuid4(),
            PROVIDER,
        )
    for actor in [EDITOR, FOREIGN]:
        with pytest.raises(PurchaseError):
            await repo.recheck(scope(actor), work.command.refund_id, body.client_request_id)
    fresh = PostgresRefundReviewRepository(factory)
    claimed = await fresh.claim(PROVIDER)
    assert claimed is not None
    assert claimed is not None and await fresh.claim(PROVIDER) is None
    await fresh.complete(claimed, snapshot(work))
    receipt = await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    assert receipt.outcome == "refunded" and receipt.refund_state == "succeeded"
    assert (await original.get(scope(MANAGER), work.case_id)).case.status == "refunded"
    assert not (await repo.list(scope(MANAGER), None)).items
    assert (
        await repo.get(scope(MANAGER), work.command.refund_id, None)
    ).refund.provider_matches is False


@pytest.mark.parametrize("state", ["missing", "processing"])
async def test_unresolved_never_reopens_review(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    state: Literal["missing", "processing"],
) -> None:
    original, _, work, repo, body = await setup_review(factory, service)
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    claimed = await repo.claim(PROVIDER)
    assert claimed is not None
    await repo.complete(claimed, snapshot(work, state))
    result = await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    assert result.outcome == "unresolved" and result.refund_state == "review"
    assert await original.claim(PROVIDER) is None


async def test_independent_original_lease_and_competing_success(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    original, _, work = await submitted(factory, service)
    repo = PostgresRefundReviewRepository(factory)
    body = SubmitRefundRecheck(client_request_id=uuid4(), reason="check")
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    claimed = await repo.claim(PROVIDER)
    assert claimed is not None
    assert claimed is not None
    async with factory() as session:
        row = await session.get(RefundRow, (work.tenant_id, work.command.refund_id))
        assert row is not None and row.lease == work.lease
    await asyncio.gather(
        original.apply(work, snapshot(work)), repo.complete(claimed, snapshot(work))
    )
    async with factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AfterSaleEventRow)
                .where(AfterSaleEventRow.action == "refund_succeeded")
            )
            == 1
        )
    assert (
        await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    ).outcome in ("refunded", "superseded")


async def test_revocation_and_forged_work(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    claimed = await repo.claim(PROVIDER)
    assert claimed is not None
    await repo.complete(
        replace(
            claimed,
            refund=replace(claimed.refund, command=replace(claimed.refund.command, refund_minor=1)),
        ),
        snapshot(work),
    )
    assert (
        await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    ).status == "running"
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(CatalogMembershipRow.actor_subject == MANAGER.subject)
            .values(is_active=False)
        )
    await repo.complete(claimed, snapshot(work))
    async with factory() as session:
        row = await session.get(RefundRecheckRow, (work.tenant_id, claimed.operation_id))
        assert row is not None and row.status == "cancelled"
        refund = await session.get(RefundRow, (work.tenant_id, work.command.refund_id))
        assert refund is not None and refund.state == "review"


async def test_audit_failure_rolls_back_business_and_operation(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    claimed = await repo.claim(PROVIDER)
    assert claimed is not None
    monkeypatch.setattr(
        repo._aftersales, "_event", AsyncMock(side_effect=RefundError("REFUND_STORAGE_UNAVAILABLE"))
    )
    with pytest.raises(RefundError):
        await repo.complete(claimed, snapshot(work))
    result = await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    assert result.status == "running"
    assert (
        await repo.get(scope(MANAGER), work.command.refund_id, PROVIDER)
    ).refund.state == "review"


async def test_changed_original_command_is_superseded(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    claimed = await repo.claim(PROVIDER)
    assert claimed is not None
    async with factory.begin() as session:
        await session.execute(
            update(RefundRow).values(notify_url="https://changed.example/refunds")
        )
    await repo.complete(claimed, snapshot(work))
    result = await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    assert result.outcome == "superseded"


@pytest.mark.parametrize("lock_kind", ["order", "refund", "membership"])
@pytest.mark.parametrize("action", ["complete", "fail"])
async def test_waiting_for_lock_rechecks_expired_lease(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    lock_kind: str,
    action: str,
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    claimed = await repo.claim(PROVIDER)
    assert claimed is not None
    async with factory.begin() as session:
        await session.execute(
            update(RefundRecheckRow).values(
                lease_until=func.clock_timestamp() + timedelta(seconds=1)
            )
        )
    async with factory.begin() as blocker:
        model, key = (
            (OrderRow, (work.tenant_id, work.order_id))
            if lock_kind == "order"
            else (RefundRow, (work.tenant_id, work.command.refund_id))
            if lock_kind == "refund"
            else (CatalogMembershipRow, (MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject))
        )
        await blocker.get(model, key, with_for_update=True)
        pending = asyncio.create_task(
            repo.complete(claimed, snapshot(work))
            if action == "complete"
            else repo.fail(claimed, "REFUND_UNAVAILABLE")
        )
        # Confirm the real query is blocked before allowing its lease to expire.
        for _ in range(100):
            async with factory() as observer:
                waiting = await observer.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' "
                        "AND pid <> pg_backend_pid()"
                    )
                )
            if waiting:
                break
            await asyncio.sleep(0.01)
        assert waiting and not pending.done()
        await asyncio.sleep(1.05)
    await pending
    result = await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    assert result.status == "running" and result.outcome is None
    assert (
        await repo.get(scope(MANAGER), work.command.refund_id, PROVIDER)
    ).refund.state == "review"
    recovered = await repo.claim(PROVIDER)
    assert recovered is not None and recovered.refund.lease != claimed.refund.lease
    await repo.complete(claimed, snapshot(work))
    await repo.complete(recovered, snapshot(work))
    assert (
        await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    ).outcome == "refunded"


async def test_notification_aggregate_history_and_concurrent_success(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, inbox, work, repo, body = await setup_review(factory, service)
    for _ in range(23):
        await inbox.notify(PROVIDER, notice(work))
    async with factory.begin() as session:
        await session.execute(
            update(RefundNotificationRow).values(state="failed", failure_code="REFUND_UNAVAILABLE")
        )
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    page = await repo.list(scope(MANAGER), None)
    assert len(page.items) == 1 and page.items[0].notification_failed == 23
    detail = await repo.get(scope(MANAGER), work.command.refund_id, None)
    assert detail.notifications_has_more and len(detail.notifications) == 20
    assert all(row.next_attempt_at is None for row in detail.notifications)
    assert (
        "transaction_id" not in detail.model_dump_json()
        and "provider_key" not in detail.model_dump_json()
    )
    manual = await repo.claim(PROVIDER)
    assert manual is not None
    await inbox.notify(PROVIDER, notice(work))
    notification = await inbox.claim(PROVIDER)
    assert notification is not None
    await asyncio.gather(
        repo.complete(manual, snapshot(work)), inbox.apply(notification, snapshot(work))
    )
    assert not (await repo.list(scope(MANAGER), PROVIDER)).items
    async with factory() as session:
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


async def test_admission_cooldown_existing_request_and_limits(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    accepted = await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    with pytest.raises(PurchaseError) as conflict:
        await repo.submit(
            scope(MANAGER),
            work.command.refund_id,
            SubmitRefundRecheck(client_request_id=uuid4(), reason="new"),
            uuid4(),
            PROVIDER,
        )
    assert conflict.value.code == "PURCHASE_CONFLICT"
    claimed = await repo.claim(PROVIDER)
    assert claimed is not None
    await repo.fail(claimed, "REFUND_UNAVAILABLE")
    with pytest.raises(PurchaseError) as cooldown:
        await repo.submit(
            scope(MANAGER),
            work.command.refund_id,
            SubmitRefundRecheck(client_request_id=uuid4(), reason="new"),
            uuid4(),
            PROVIDER,
        )
    assert cooldown.value.code == "PURCHASE_CONFLICT"
    async with factory.begin() as session:
        row = await session.get(RefundRecheckRow, (work.tenant_id, accepted.operation_id))
        assert row is not None
        row.created_at -= timedelta(seconds=60)
        columns = {
            column.name: getattr(row, column.name) for column in RefundRecheckRow.__table__.columns
        }
        for _ in range(99):
            session.add(
                RefundRecheckRow(**{**columns, "id": uuid4(), "client_request_id": uuid4()})
            )
    assert (
        await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), None)
    ).operation_id == accepted.operation_id
    with pytest.raises(PurchaseError) as limit:
        await repo.submit(
            scope(MANAGER),
            work.command.refund_id,
            SubmitRefundRecheck(client_request_id=uuid4(), reason="new"),
            uuid4(),
            PROVIDER,
        )
    assert limit.value.code == "PURCHASE_CAPACITY"
    detail = await repo.get(scope(MANAGER), work.command.refund_id, PROVIDER)
    assert detail.rechecks_has_more and len(detail.rechecks) == 20


async def test_exhausted_crash_retries_and_cancel_before_claim(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    for _ in range(3):
        assert await repo.claim(PROVIDER) is not None
        async with factory.begin() as session:
            await session.execute(
                update(RefundRecheckRow).values(
                    lease_until=func.clock_timestamp() - timedelta(seconds=1)
                )
            )
    assert await repo.claim(PROVIDER) is None
    result = await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    assert result.status == "failed" and result.failure_code == "REFUND_UNAVAILABLE"


@pytest.mark.parametrize(
    "mismatch", ["actor", "provider", "order", "case", "submitted", "approver", "lease"]
)
async def test_forged_work_cannot_finish_or_fail(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, mismatch: str
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    claimed = await repo.claim(PROVIDER)
    assert claimed is not None
    changes: dict[str, dict[str, Any]] = {
        "order": {"order_id": uuid4()},
        "case": {"case_id": uuid4()},
        "submitted": {"submitted": False},
        "approver": {"actor": scope(EDITOR)},
        "lease": {"lease": uuid4()},
    }
    fake = (
        replace(claimed, actor=scope(EDITOR))
        if mismatch == "actor"
        else replace(claimed, provider_key="wrong")
        if mismatch == "provider"
        else replace(
            claimed,
            refund=replace(
                claimed.refund,
                **changes[mismatch],
            ),
        )
    )
    await repo.complete(fake, snapshot(work))
    await repo.fail(fake, "REFUND_UNAVAILABLE")
    assert (
        await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    ).status == "running"


@pytest.mark.parametrize("mismatch", ["unsubmitted", "provider", "unconfigured", "succeeded"])
async def test_admission_requires_submitted_matching_active_original(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, mismatch: str
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    key: str | None = PROVIDER
    async with factory.begin() as session:
        if mismatch == "unsubmitted":
            await session.execute(update(RefundRow).values(submitted_at=None))
        if mismatch == "succeeded":
            await session.execute(update(RefundRow).values(state="succeeded"))
    if mismatch == "provider":
        key = "other"
    if mismatch == "unconfigured":
        key = None
    with pytest.raises(RefundError) as failure:
        await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), key)
    assert failure.value.code == "REFUND_REVIEW_REQUIRED"


@pytest.mark.parametrize(
    "phase", ["submit", "claim", "complete", "fail", "replay", "get", "list", "recheck"]
)
async def test_current_manager_required_at_every_boundary(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    phase: str,
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    if phase not in ("submit", "get", "list"):
        await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    claimed = await repo.claim(PROVIDER) if phase in ("complete", "fail") else None
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(CatalogMembershipRow.actor_subject == MANAGER.subject)
            .values(role="catalog_editor")
        )
    if phase in ("claim", "complete", "fail"):
        if phase == "claim":
            assert await repo.claim(PROVIDER) is None
        else:
            assert claimed is not None
            if phase == "complete":
                await repo.complete(claimed, snapshot(work))
            else:
                await repo.fail(claimed, "REFUND_UNAVAILABLE")
        async with factory() as session:
            row = await session.scalar(select(RefundRecheckRow))
            assert row is not None and row.outcome == "cancelled"
    else:
        with pytest.raises(PurchaseError) as forbidden:
            if phase in ("submit", "replay"):
                await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
            elif phase == "get":
                await repo.get(scope(MANAGER), work.command.refund_id, None)
            elif phase == "list":
                await repo.list(scope(MANAGER), None)
            else:
                await repo.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
        assert forbidden.value.code == "PURCHASE_FORBIDDEN"


async def test_list_keyset_pagination_uses_one_aggregate_and_one_batch_image_query(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, _, work, repo, _ = await setup_review(factory, service)
    async with factory.begin() as session:
        rows = await repo._locks(session, work.tenant_id, work.command.refund_id)
        order = await repo._order(session, rows)
        tables = [
            OrderRow.__table__,
            CheckoutRow.__table__,
            PaymentRow.__table__,
            AfterSaleRow.__table__,
            RefundRow.__table__,
        ]
        originals = [order, *rows]
        for _ in range(22):
            order_id, payment_id, case_id, refund_id = uuid4(), uuid4(), uuid4(), uuid4()
            transaction = uuid4().hex
            replacements: list[dict[str, Any]] = [
                {"id": order_id, "order_no": order_id.hex},
                {"order_id": order_id},
                {
                    "id": payment_id,
                    "order_id": order_id,
                    "request_id": uuid4(),
                    "transaction_id": transaction,
                },
                {
                    "id": case_id,
                    "order_id": order_id,
                    "payment_id": payment_id,
                    "order_no": order_id.hex,
                },
                {
                    "id": refund_id,
                    "order_id": order_id,
                    "payment_id": payment_id,
                    "case_id": case_id,
                    "transaction_id": transaction,
                },
            ]
            for table, original, replacement in zip(tables, originals, replacements, strict=True):
                values = {column.name: getattr(original, column.name) for column in table.columns}
                await session.execute(
                    insert(cast(Table, table)).values(**{**values, **replacement})
                )
    statements: list[str] = []
    engine = factory.kw["bind"].sync_engine

    def capture(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        first = await repo.list(scope(MANAGER), None)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    # Customer + membership authorization, aggregate business query, and one image batch.
    assert (
        len(
            [
                statement
                for statement in statements
                if statement.lstrip().upper().startswith("SELECT")
            ]
        )
        == 4
    )
    assert sum("FROM products" in statement for statement in statements) == 1
    assert len(first.items) == 20 and first.has_more and first.next_cursor
    second = await repo.list(scope(MANAGER), None, cursor=UUID(first.next_cursor))
    assert len(second.items) == 3 and not second.has_more and second.next_cursor is None
    ids = [row.refund_id for row in (*first.items, *second.items)]
    assert ids == sorted(ids, reverse=True) and len(set(ids)) == 23


async def test_request_identity_bound_even_for_other_current_managers(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, _, work, repo, body = await setup_review(factory, service)
    await repo.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(CatalogMembershipRow.actor_subject == EDITOR.subject)
            .values(role="catalog_manager")
        )
    with pytest.raises(PurchaseError) as missing:
        await repo.recheck(scope(EDITOR), work.command.refund_id, body.client_request_id)
    assert missing.value.code == "PURCHASE_NOT_FOUND"
    with pytest.raises(PurchaseError) as conflict:
        await repo.submit(scope(EDITOR), work.command.refund_id, body, uuid4(), PROVIDER)
    assert conflict.value.code == "PURCHASE_CONFLICT"
