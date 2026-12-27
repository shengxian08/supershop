import asyncio
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.engine import Result
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import Executable

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.fulfillment import DispatchInput, FulfillmentService, ReceiveInput
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseOrder, PurchaseScope, scope
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.fulfillment_models import FulfillmentActionRow
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    OrderRow,
    ShipmentRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from ecommerce_agent.modules.ordering.adapters.sqlalchemy_repository import (
    SqlAlchemyOrderQueryRepository,
)
from ecommerce_agent.tools.adapters.list_managed_orders import ListManagedOrdersTool
from ecommerce_agent.tools.contracts import ToolContext
from ecommerce_agent.tools.errors import ToolArgumentValidationError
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


async def paid_order(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> tuple[PostgresPurchasingRepository, PurchaseOrder, UUID]:
    purchases, payments, order, product_id = await prepared(factory, service)
    await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    await payments.apply(
        work,
        ProviderSnapshot(
            "paid", work.command.trade_no, order.total_amount_minor, "CNY", "fulfill-transaction"
        ),
    )
    return purchases, order, product_id


async def test_dispatch_receive_restart_and_replay(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    purchases, order, product_id = await paid_order(factory, service)
    repo = PostgresFulfillmentRepository(factory)
    command = DispatchInput(
        client_request_id=uuid4(), carrier="顺丰", tracking_number="SF123456789"
    )
    before = await purchases.inventory(scope(MANAGER), product_id)
    assert (await repo.get(scope(MANAGER), order.order_id)).shipment is None
    view = await repo.dispatch(scope(MANAGER), order.order_id, command, uuid4())
    assert view.shipment and view.shipment.source == "merchant_recorded"
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "shipped"
    assert (
        await PostgresFulfillmentRepository(factory).dispatch(
            scope(MANAGER), order.order_id, command, uuid4()
        )
        == view
    )
    received = await repo.receive(
        scope(MANAGER),
        order.order_id,
        ReceiveInput(client_request_id=uuid4(), shipment_id=view.shipment.shipment_id),
        uuid4(),
    )
    assert received.shipment and received.shipment.status == "delivered"
    assert received.shipment.source == "customer_confirmed"
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "delivered"
    assert await purchases.inventory(scope(MANAGER), product_id) == before
    assert len(received.events) == 2
    assert (await repo.detail(scope(MANAGER), order.order_id)).fulfillment == received
    assert "shipping" not in (await repo.orders(scope(MANAGER))).model_dump_json()


@pytest.mark.parametrize(
    "case",
    [
        "editor",
        "foreign",
        "subject",
        "customer",
        "unpaid",
        "revoked",
        "changed",
        "concurrent",
        "wrong_shipment",
        "rollback",
    ],
)
async def test_fulfillment_boundaries(
    case: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    repo = PostgresFulfillmentRepository(factory)
    body = DispatchInput(client_request_id=uuid4(), carrier="顺丰", tracking_number="SF123")
    if case in {"editor", "foreign", "revoked"}:
        actor = EDITOR if case == "editor" else FOREIGN if case == "foreign" else MANAGER
        if case == "revoked":
            async with factory.begin() as session:
                await session.execute(
                    update(CatalogMembershipRow)
                    .where(
                        CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                        CatalogMembershipRow.customer_id == MANAGER.customer_id,
                    )
                    .values(is_active=False)
                )
        with pytest.raises(PurchaseError):
            await repo.dispatch(scope(actor), order.order_id, body, uuid4())
        with pytest.raises(PurchaseError):
            await repo.detail(scope(actor), order.order_id)
        return
    if case in {"subject", "customer"}:
        who = PurchaseScope(
            MANAGER.tenant_id,
            MANAGER.customer_id if case == "subject" else EDITOR.customer_id,
            "other" if case == "subject" else "editor",
        )
        with pytest.raises(PurchaseError):
            await repo.get(who, order.order_id)
        with pytest.raises(PurchaseError):
            await repo.receive(
                who,
                order.order_id,
                ReceiveInput(client_request_id=uuid4(), shipment_id=uuid4()),
                uuid4(),
            )
        return
    if case == "unpaid":
        async with factory.begin() as session:
            await session.execute(
                update(OrderRow)
                .where(OrderRow.tenant_id == MANAGER.tenant_id, OrderRow.id == order.order_id)
                .values(status="pending_payment")
            )
        with pytest.raises(PurchaseError, match="Commerce"):
            await repo.dispatch(scope(MANAGER), order.order_id, body, uuid4())
        return
    if case == "rollback":

        async def fail(*args: object, **kwargs: object) -> None:
            raise OSError("PRIVATE_AUDIT_FAILURE")

        monkeypatch.setattr(repo, "_record", fail)
        with pytest.raises(PurchaseError):
            await repo.dispatch(scope(MANAGER), order.order_id, body, uuid4())
        assert (await purchases.order(scope(MANAGER), order.order_id)).status == "paid"
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 0
        return
    if case == "concurrent":
        results = await asyncio.gather(
            *[repo.dispatch(scope(MANAGER), order.order_id, body, uuid4()) for _ in range(2)]
        )
        assert results[0] == results[1]
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(FulfillmentActionRow)) == 1
        return
    view = await repo.dispatch(scope(MANAGER), order.order_id, body, uuid4())
    assert view.shipment
    if case == "changed":
        with pytest.raises(PurchaseError) as error:
            await repo.dispatch(
                scope(MANAGER),
                order.order_id,
                body.model_copy(update={"tracking_number": "CHANGED"}),
                uuid4(),
            )
        assert error.value.code == "PURCHASE_CONFLICT"
    else:
        with pytest.raises(PurchaseError):
            await repo.receive(
                scope(MANAGER),
                order.order_id,
                ReceiveInput(client_request_id=uuid4(), shipment_id=uuid4()),
                uuid4(),
            )


@pytest.mark.parametrize("transition", ["dispatch", "receive"])
async def test_agent_logistics_reads_one_consistent_snapshot(
    transition: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresFulfillmentRepository(factory)
    dispatch = DispatchInput(
        client_request_id=uuid4(), carrier="顺丰", tracking_number="SF-CONSISTENT"
    )
    shipment_id = uuid4()
    if transition == "receive":
        view = await repo.dispatch(scope(MANAGER), order.order_id, dispatch, uuid4())
        assert view.shipment
        shipment_id = view.shipment.shipment_id
    original = AsyncSession.execute
    fired = False

    async def execute(
        self: AsyncSession, statement: Executable, *args: Any, **kwargs: Any
    ) -> Result[Any]:
        nonlocal fired
        result = await original(self, statement, *args, **kwargs)
        if not fired and "FROM orders" in str(statement):
            fired = True
            if transition == "dispatch":
                await repo.dispatch(scope(MANAGER), order.order_id, dispatch, uuid4())
            else:
                await repo.receive(
                    scope(MANAGER),
                    order.order_id,
                    ReceiveInput(client_request_id=uuid4(), shipment_id=shipment_id),
                    uuid4(),
                )
        return result

    monkeypatch.setattr(AsyncSession, "execute", execute)
    result = await SqlAlchemyOrderQueryRepository(factory).get_status_for_customer(
        MANAGER.tenant_id, MANAGER.customer_id, order.order_no, subject=MANAGER.subject
    )
    assert fired and result
    if transition == "dispatch":
        assert result.status == "paid" and result.shipment is None
    else:
        assert result.status == "shipped" and result.shipment
        assert result.shipment.status == "label_created"
        assert result.shipment.latest_event and "商家" in result.shipment.latest_event.description


@pytest.mark.parametrize(
    "case",
    [
        "review",
        "amount",
        "reservation",
        "two_commands",
        "receive_replay",
        "receive_rollback",
        "revoke_replay",
    ],
)
async def test_fulfillment_payment_and_commit_guards(
    case: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    repo = PostgresFulfillmentRepository(factory)
    dispatch = DispatchInput(client_request_id=uuid4(), carrier="顺丰", tracking_number="SF-GUARDS")
    if case in {"review", "amount", "reservation"}:
        async with factory.begin() as session:
            if case == "reservation":
                await session.execute(
                    update(CheckoutRow)
                    .where(
                        CheckoutRow.tenant_id == MANAGER.tenant_id,
                        CheckoutRow.order_id == order.order_id,
                    )
                    .values(reservation_status="held")
                )
            else:
                values: dict[str, object] = (
                    {"state": "review"} if case == "review" else {"amount_minor": 1}
                )
                await session.execute(
                    update(PaymentRow)
                    .where(
                        PaymentRow.tenant_id == MANAGER.tenant_id,
                        PaymentRow.order_id == order.order_id,
                    )
                    .values(**values)
                )
        with pytest.raises(PurchaseError) as failure:
            await repo.dispatch(scope(MANAGER), order.order_id, dispatch, uuid4())
        assert failure.value.code == "ORDER_STATE_CONFLICT"
        return
    if case == "two_commands":
        other = dispatch.model_copy(
            update={"client_request_id": uuid4(), "tracking_number": "SF-OTHER"}
        )
        results = await asyncio.gather(
            repo.dispatch(scope(MANAGER), order.order_id, dispatch, uuid4()),
            repo.dispatch(scope(MANAGER), order.order_id, other, uuid4()),
            return_exceptions=True,
        )
        assert sum(isinstance(result, PurchaseError) for result in results) == 1
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 1
        return
    view = await repo.dispatch(scope(MANAGER), order.order_id, dispatch, uuid4())
    assert view.shipment
    receive = ReceiveInput(client_request_id=uuid4(), shipment_id=view.shipment.shipment_id)
    if case == "revoke_replay":
        async with factory.begin() as session:
            await session.execute(
                update(CatalogMembershipRow)
                .where(
                    CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                    CatalogMembershipRow.customer_id == MANAGER.customer_id,
                )
                .values(is_active=False)
            )
        with pytest.raises(PurchaseError) as failure:
            await repo.dispatch(scope(MANAGER), order.order_id, dispatch, uuid4())
        assert failure.value.code == "PURCHASE_FORBIDDEN"
        return
    if case == "receive_rollback":

        async def fail(*args: object, **kwargs: object) -> None:
            raise OSError("PRIVATE_RECEIPT_FAILURE")

        monkeypatch.setattr(repo, "_record", fail)
        with pytest.raises(PurchaseError):
            await repo.receive(scope(MANAGER), order.order_id, receive, uuid4())
        assert (await purchases.order(scope(MANAGER), order.order_id)).status == "shipped"
        assert await repo.get(scope(MANAGER), order.order_id) == view
        return
    results = await asyncio.gather(
        *[repo.receive(scope(MANAGER), order.order_id, receive, uuid4()) for _ in range(2)]
    )
    assert results[0] == results[1] and len(results[0].events) == 2
    with pytest.raises(PurchaseError) as failure:
        await repo.receive(
            scope(MANAGER),
            order.order_id,
            receive.model_copy(update={"shipment_id": uuid4()}),
            uuid4(),
        )
    assert failure.value.code == "PURCHASE_CONFLICT"
    with pytest.raises(PurchaseError):
        await repo.receive(
            scope(MANAGER),
            order.order_id,
            receive.model_copy(update={"client_request_id": uuid4()}),
            uuid4(),
        )


async def test_merchant_pagination_is_bounded_and_hides_addresses(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    async with factory.begin() as session:
        checkout = await session.get(CheckoutRow, (MANAGER.tenant_id, order.order_id))
        payment = await session.scalar(
            select(PaymentRow).where(PaymentRow.order_id == order.order_id)
        )
        assert checkout and payment
        for index in range(22):
            order_id = uuid4()
            session.add(
                OrderRow(
                    tenant_id=MANAGER.tenant_id,
                    id=order_id,
                    customer_id=MANAGER.customer_id,
                    order_no=f"PAGINATION-{index}",
                    status="paid" if index < 20 else "shipped",
                    created_at=order.created_at + timedelta(seconds=index + 1),
                    currency="CNY",
                    total_amount_minor=order.total_amount_minor,
                )
            )
            await session.flush()
            fields = {
                column.name: getattr(checkout, column.name)
                for column in CheckoutRow.__table__.columns
            }
            fields["order_id"] = order_id
            session.add(CheckoutRow(**fields))
            await session.flush()
            pay_fields = {
                column.name: getattr(payment, column.name)
                for column in PaymentRow.__table__.columns
            }
            pay_fields.update(
                id=uuid4(),
                order_id=order_id,
                request_id=uuid4(),
                transaction_id=f"pagination-{index}",
            )
            session.add(PaymentRow(**pay_fields))
    repo = PostgresFulfillmentRepository(factory)
    first = await repo.orders(scope(MANAGER))
    assert len(first.items) == 20 and first.has_more and first.next_cursor
    assert all(item.status == "paid" for item in first.items)
    assert first.next_cursor.startswith("0:")
    second = await repo.orders(scope(MANAGER), first.next_cursor)
    tool = ListManagedOrdersTool(FulfillmentService(repo))
    assert (
        await tool.invoke(
            context=ToolContext(MANAGER),
            arguments={"cursor": first.next_cursor},
        )
        == second
    )
    with pytest.raises(ToolArgumentValidationError):
        await tool.invoke(context=ToolContext(MANAGER), arguments={"cursor": f"9:{order.order_id}"})
    assert len(second.items) == 3 and not second.has_more and second.next_cursor is None
    assert [item.status for item in second.items] == ["paid", "shipped", "shipped"]
    assert len({item.order_id for item in first.items + second.items}) == 23
    assert (
        "shipping" not in first.model_dump_json() and "13800000000" not in first.model_dump_json()
    )
    assert not (await repo.orders(scope(FOREIGN))).items
    anchor = first.items[-1].order_id
    await repo.dispatch(
        scope(MANAGER),
        anchor,
        DispatchInput(
            client_request_id=uuid4(),
            carrier="Test",
            tracking_number="QUEUE-ANCHOR",
        ),
        uuid4(),
    )
    following = await repo.orders(scope(MANAGER), first.next_cursor)
    assert len(following.items) == 4
    assert following.items[0].status == "paid"
    assert len({item.order_id for item in first.items + following.items}) == 23
    refreshed = await repo.orders(scope(MANAGER))
    assert all(item.status == "paid" for item in refreshed.items)
    assert anchor not in {item.order_id for item in refreshed.items}
    with pytest.raises(PurchaseError):
        await repo.orders(scope(FOREIGN), first.next_cursor)
