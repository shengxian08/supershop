"""Priority pages are owner-scoped and survive cancellation of their cursor anchor."""
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.customer_orders import CustomerOrderService, CustomerOrdersQuery
from ecommerce_agent.commerce.purchasing import (
    CartChange,
    CheckoutInput,
    PurchaseError,
    PurchaseOrder,
    scope,
)
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    PurchaseReceiptRow,
)
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.commerce.test_purchasing import address, stocked
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def seed(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> tuple[PostgresPurchasingRepository, list[PurchaseOrder]]:
    repo, product = await stocked(factory, service, quantity=100)
    cart = await repo.change_cart(scope(MANAGER), CartChange(
        client_request_id=uuid4(), expected_version=0, product_id=product, quantity=1,
    ), uuid4())
    original = await repo.checkout(scope(MANAGER), CheckoutInput(
        client_request_id=uuid4(), cart_version=cart.version, quote_digest=cart.quote_digest,
        shipping=address(),
    ), uuid4())
    rows = [original]
    async with factory.begin() as session:
        for index in range(1, 30):
            status = "pending_payment" if index % 2 else "paid"
            if index == 26:
                status = "delivered"
            elif index >= 27:
                status = "cancelled"
            row = original.model_copy(update={
                "order_id": uuid4(), "order_no": f"QUEUE-{index:02}", "status": status,
                "created_at": original.created_at + timedelta(seconds=index),
                "cancelled_reason": "user" if status == "cancelled" else None,
            })
            rows.append(row)
            session.add(OrderRow(
                tenant_id=MANAGER.tenant_id, id=row.order_id, customer_id=MANAGER.customer_id,
                order_no=row.order_no, status=status, currency=row.currency,
                total_amount_minor=row.total_amount_minor, created_at=row.created_at,
            ))
        await session.flush()
        for row in rows[1:]:
            session.add(CheckoutRow(
                tenant_id=MANAGER.tenant_id, order_id=row.order_id,
                customer_id=MANAGER.customer_id, actor_subject=MANAGER.subject,
                trace_id=uuid4(), shipping=row.shipping.model_dump(mode="json"),
                items=[line.model_dump(mode="json") for line in row.items],
                created_at=row.created_at, expires_at=row.expires_at,
                reservation_status="released" if row.status == "cancelled" else (
                    "held" if row.status == "pending_payment" else "consumed"
                ), cancelled_reason=row.cancelled_reason,
            ))
    return repo, rows


async def test_global_priority_pages_put_older_actionable_orders_before_new_cancelled_history(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    repo, rows = await seed(factory, service)
    first = await repo.orders(scope(MANAGER))
    assert len(first.items) == 20 and first.has_more
    assert all(row.status in ("pending_payment", "paid") for row in first.items)
    assert first.next_cursor == f"0:{rows[6].order_id}"
    second = await repo.orders(scope(MANAGER), first.next_cursor)
    assert [row.order_id for row in (*first.items, *second.items)] == [
        *(row.order_id for row in reversed(rows[:26])), rows[26].order_id,
        *(row.order_id for row in reversed(rows[27:])),
    ]
    assert not second.has_more
    with pytest.raises(PurchaseError) as denied:
        await repo.orders(scope(EDITOR), first.next_cursor)
    assert denied.value.code == "PURCHASE_NOT_FOUND"


async def test_original_cursor_phase_keeps_older_pending_orders_after_anchor_cancellation(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    repo, rows = await seed(factory, service)
    first = await repo.orders(scope(MANAGER))
    anchor = first.items[-1]
    async with factory.begin() as session:
        await session.execute(update(OrderRow).where(
            OrderRow.id == anchor.order_id,
        ).values(status="cancelled"))
        await session.execute(update(CheckoutRow).where(
            CheckoutRow.order_id == anchor.order_id,
        ).values(
            reservation_status="released", cancelled_reason="user",
        ))
    following = await repo.orders(scope(MANAGER), first.next_cursor)
    pending = [row.order_id for row in following.items if row.status in ("pending_payment", "paid")]
    assert pending == [row.order_id for row in reversed(rows[:6])]
    assert any(row.order_id == anchor.order_id and row.status == "cancelled"
               for row in following.items)
    # An old UUID cursor remains readable for already-open clients.
    assert (await repo.orders(scope(MANAGER), rows[27].order_id)).items


async def test_exact_new_cancel_receipt_moves_pending_reconciliation_to_back_without_state_change(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    repo, rows = await seed(factory, service)
    accepted = rows[25]
    async with factory.begin() as session:
        session.add(PurchaseReceiptRow(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id,
            actor_subject=MANAGER.subject, request_id=uuid4(), fingerprint="a" * 64,
            kind="cancel", result={"order_id": str(accepted.order_id)},
            created_at=accepted.created_at,
        ))
        session.add(PurchaseReceiptRow(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id,
            actor_subject="another-subject", request_id=uuid4(), fingerprint="b" * 64,
            kind="cancel", result={"order_id": str(rows[24].order_id)},
            created_at=accepted.created_at,
        ))
    first = await repo.orders(scope(MANAGER))
    assert first.items[0].order_id == rows[24].order_id
    second = await repo.orders(scope(MANAGER), first.next_cursor)
    all_rows = [*first.items, *second.items]
    assert all_rows[-1].order_id == accepted.order_id
    assert all_rows[-1].status == "pending_payment" and all_rows[-1].cancellation_requested
    reader = CustomerOrderService(repo)
    cursor: str | UUID | None = None
    seen: list[UUID] = []
    for _ in range(5):
        page = await reader.read(MANAGER, CustomerOrdersQuery(cursor=cursor, limit=8))
        seen.extend(row.order_id for row in page.items)
        cursor = page.next_cursor
        if not page.has_more:
            break
    assert seen == [row.order_id for row in all_rows] and len(set(seen)) == 30


async def test_http_phase_cursor_is_bounded_owned_and_excludes_internal_metadata(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed(factory, service)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    headers = harness.headers(tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id,
                              subject=MANAGER.subject)
    async with app_lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test", headers=headers,
    ) as client:
        first = await client.get("/commerce/orders")
        assert first.status_code == 200
        page = first.json()
        assert set(page) == {"items", "has_more", "next_cursor"}
        assert page["next_cursor"].startswith("0:")
        following = await client.get("/commerce/orders", params={"cursor": page["next_cursor"]})
        assert following.status_code == 200 and len(following.json()["items"]) == 10
        oversized = await client.get("/commerce/orders", params={"cursor": "x" * 39})
        assert oversized.status_code == 422
        foreign = harness.headers(tenant_id=EDITOR.tenant_id, customer_id=EDITOR.customer_id,
                                  subject=EDITOR.subject)
        denied = await client.get("/commerce/orders", params={"cursor": page["next_cursor"]},
                                  headers=foreign)
        assert denied.status_code == 404
