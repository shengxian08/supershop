import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalInput
from ecommerce_agent.commerce.fulfillment import DispatchInput, ReceiveInput
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.infrastructure.database.dispatch_proposal_models import DispatchProposalRow
from ecommerce_agent.infrastructure.database.dispatch_proposals import (
    PostgresDispatchProposalRepository,
)
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.fulfillment_models import FulfillmentActionRow
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    OrderRow,
    ShipmentRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_proposal_confirmation_and_immutable_replay(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    body = DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123")
    request_id = uuid4()
    proposal = await repo.propose(scope(MANAGER), request_id, uuid4(), body)
    fulfillment = PostgresFulfillmentRepository(factory)
    assert proposal.status == "pending" and proposal.result is None
    assert "shipping" not in proposal.model_dump_json()
    assert (await fulfillment.get(scope(MANAGER), order.order_id)).shipment is None
    assert await repo.propose(scope(MANAGER), request_id, uuid4(), body) == proposal
    with pytest.raises(PurchaseError) as error:
        await repo.propose(
            scope(MANAGER), request_id, uuid4(), body.model_copy(update={"carrier": "中通"})
        )
    assert error.value.code == "PURCHASE_CONFLICT"
    applied = await repo.confirm(scope(MANAGER), proposal.proposal_id, proposal.digest)
    assert applied.status == "applied" and applied.result and applied.result.shipment
    await fulfillment.receive(
        scope(MANAGER),
        order.order_id,
        ReceiveInput(client_request_id=uuid4(), shipment_id=applied.result.shipment.shipment_id),
        uuid4(),
    )
    assert (
        await PostgresDispatchProposalRepository(factory).confirm(
            scope(MANAGER), proposal.proposal_id, proposal.digest
        )
        == applied
    )
    assert applied.result.shipment.status == "label_created"


async def test_manual_dispatch_makes_proposal_stale(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    proposal = await repo.propose(
        scope(MANAGER),
        uuid4(),
        uuid4(),
        DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123"),
    )
    await PostgresFulfillmentRepository(factory).dispatch(
        scope(MANAGER),
        order.order_id,
        DispatchInput(client_request_id=uuid4(), carrier="中通", tracking_number="OTHER"),
        uuid4(),
    )
    result = await repo.confirm(scope(MANAGER), proposal.proposal_id, proposal.digest)
    assert result.status == "stale" and result.result is None


@pytest.mark.parametrize(
    "change",
    ["shipping", "items", "customer", "subject", "payment", "amount", "reservation", "order"],
)
async def test_changed_business_snapshot_is_stale(
    change: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    proposal = await repo.propose(
        scope(MANAGER),
        uuid4(),
        uuid4(),
        DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123"),
    )
    async with factory.begin() as session:
        checkout = await session.get(CheckoutRow, (MANAGER.tenant_id, order.order_id))
        payment = await session.scalar(
            select(PaymentRow).where(PaymentRow.order_id == order.order_id)
        )
        assert checkout and payment
        if change == "shipping":
            checkout.shipping = {**checkout.shipping, "recipient": "Changed"}
        elif change == "items":
            checkout.items = [{**checkout.items[0], "name": "Changed"}]
        elif change == "customer":
            checkout.customer_id = EDITOR.customer_id
        elif change == "subject":
            checkout.actor_subject = "different-customer-subject"
        elif change == "payment":
            payment.state = "review"
        elif change == "amount":
            payment.amount_minor += 1
        elif change == "reservation":
            checkout.reservation_status = "held"
        else:
            await session.execute(
                update(OrderRow).where(OrderRow.id == order.order_id).values(status="processing")
            )
    assert (
        await repo.confirm(scope(MANAGER), proposal.proposal_id, proposal.digest)
    ).status == "stale"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 0


@pytest.mark.parametrize("operation", ["confirm", "reject", "get", "list"])
@pytest.mark.parametrize("identity", ["revoked", "foreign", "customer", "subject"])
async def test_full_identity_and_current_manager_permission(
    operation: str,
    identity: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    proposal = await repo.propose(
        scope(MANAGER),
        uuid4(),
        uuid4(),
        DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123"),
    )
    who = scope(MANAGER)
    async with factory.begin() as session:
        if identity == "revoked":
            await session.execute(
                update(CatalogMembershipRow)
                .where(
                    CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                    CatalogMembershipRow.customer_id == MANAGER.customer_id,
                )
                .values(is_active=False)
            )
        elif identity == "foreign":
            who = scope(FOREIGN)
        elif identity == "customer":
            who = scope(EDITOR)
            await session.execute(
                update(CatalogMembershipRow)
                .where(
                    CatalogMembershipRow.tenant_id == who.tenant_id,
                    CatalogMembershipRow.customer_id == who.customer_id,
                )
                .values(role="catalog_manager")
            )
        else:
            who = PurchaseScope(MANAGER.tenant_id, MANAGER.customer_id, "another-manager-subject")
            session.add(
                CatalogMembershipRow(
                    tenant_id=who.tenant_id,
                    customer_id=who.customer_id,
                    actor_subject=who.subject,
                    role="catalog_manager",
                    is_active=True,
                )
            )
    if operation == "list" and identity != "revoked":
        assert await repo.list(who) == ()
        return
    with pytest.raises(PurchaseError) as failure:
        if operation == "list":
            await repo.list(who)
        elif operation == "confirm":
            await repo.confirm(who, proposal.proposal_id, proposal.digest)
        elif operation == "reject":
            await repo.reject(who, proposal.proposal_id)
        else:
            await repo.get(who, proposal.proposal_id)
    assert failure.value.code == (
        "PURCHASE_FORBIDDEN" if identity == "revoked" else "PURCHASE_NOT_FOUND"
    )


@pytest.mark.parametrize("race", ["confirm", "reject", "dispatch"])
async def test_concurrent_operations_execute_at_most_once(
    race: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    proposal = await repo.propose(
        scope(MANAGER),
        uuid4(),
        uuid4(),
        DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123"),
    )
    confirm = repo.confirm(scope(MANAGER), proposal.proposal_id, proposal.digest)
    other = (
        repo.confirm(scope(MANAGER), proposal.proposal_id, proposal.digest)
        if race == "confirm"
        else repo.reject(scope(MANAGER), proposal.proposal_id)
        if race == "reject"
        else PostgresFulfillmentRepository(factory).dispatch(
            scope(MANAGER),
            order.order_id,
            DispatchInput(client_request_id=uuid4(), carrier="中通", tracking_number="DIRECT"),
            uuid4(),
        )
    )
    results = await asyncio.gather(confirm, other, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            assert (
                race == "dispatch"
                and isinstance(result, PurchaseError)
                and result.code == "ORDER_STATE_CONFLICT"
            )
    final = await repo.get(scope(MANAGER), proposal.proposal_id)
    assert final.status in ({"applied", "rejected"} if race == "reject" else {"applied", "stale"})
    async with factory() as session:
        expected = 0 if final.status == "rejected" else 1
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == expected
        assert (
            await session.scalar(select(func.count()).select_from(FulfillmentActionRow)) == expected
        )


@pytest.mark.parametrize("failure_point", ["audit", "snapshot"])
async def test_execution_failure_rolls_back_everything(
    failure_point: str,
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    proposal = await repo.propose(
        scope(MANAGER),
        uuid4(),
        uuid4(),
        DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123"),
    )

    async def fail(*args: object, **kwargs: object) -> None:
        raise OSError("PRIVATE_EXECUTION_FAILURE")

    def fail_snapshot(*args: object) -> None:
        raise PurchaseError("PURCHASE_CAPACITY")

    if failure_point == "audit":
        monkeypatch.setattr(repo._fulfillment, "_record", fail)
    else:
        monkeypatch.setattr(
            "ecommerce_agent.infrastructure.database.dispatch_proposals._bounded", fail_snapshot
        )
    with pytest.raises(PurchaseError):
        await repo.confirm(scope(MANAGER), proposal.proposal_id, proposal.digest)
    assert (await repo.get(scope(MANAGER), proposal.proposal_id)).status == "pending"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 0
        assert await session.scalar(select(func.count()).select_from(FulfillmentActionRow)) == 0
        row = await session.get(OrderRow, (MANAGER.tenant_id, order.order_id))
        assert row and row.status == "paid"


@pytest.mark.parametrize("lock", ["checkout", "payment", "order"])
async def test_lock_wait_does_not_extend_expiry(
    lock: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    proposal = await repo.propose(
        scope(MANAGER),
        uuid4(),
        uuid4(),
        DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123"),
    )
    async with factory.begin() as session:
        row = await session.get(DispatchProposalRow, (MANAGER.tenant_id, proposal.proposal_id))
        assert row
        row.expires_at = await repo._db._clock(session) + timedelta(seconds=0.7)
    async with factory.begin() as blocker:
        if lock == "checkout":
            await blocker.get(
                CheckoutRow, (MANAGER.tenant_id, order.order_id), with_for_update=True
            )
        elif lock == "payment":
            await blocker.scalar(
                select(PaymentRow).where(PaymentRow.order_id == order.order_id).with_for_update()
            )
        else:
            await blocker.get(OrderRow, (MANAGER.tenant_id, order.order_id), with_for_update=True)
        pending = asyncio.create_task(
            repo.confirm(scope(MANAGER), proposal.proposal_id, proposal.digest)
        )
        await asyncio.sleep(1)
        assert not pending.done()
    result = await pending
    assert result.status == "expired" and result.result is None
    assert (
        await PostgresFulfillmentRepository(factory).get(scope(MANAGER), order.order_id)
    ).shipment is None


async def test_capacity_list_reject_and_manager_can_propose_other_customers_order(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    async with factory.begin() as session:
        await session.execute(
            update(CheckoutRow)
            .where(CheckoutRow.order_id == order.order_id)
            .values(customer_id=EDITOR.customer_id, actor_subject=EDITOR.subject)
        )
        await session.execute(
            update(OrderRow)
            .where(OrderRow.id == order.order_id)
            .values(customer_id=EDITOR.customer_id)
        )
        await session.execute(
            update(PaymentRow)
            .where(PaymentRow.order_id == order.order_id)
            .values(customer_id=EDITOR.customer_id, actor_subject=EDITOR.subject)
        )
    repo = PostgresDispatchProposalRepository(factory)
    body = DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123")
    proposals = [await repo.propose(scope(MANAGER), uuid4(), uuid4(), body) for _ in range(20)]
    with pytest.raises(PurchaseError) as failure:
        await repo.propose(scope(MANAGER), uuid4(), uuid4(), body)
    assert failure.value.code == "PURCHASE_CAPACITY"
    assert len(await repo.list(scope(MANAGER))) == 20
    rejected = await repo.reject(scope(MANAGER), proposals[0].proposal_id)
    assert rejected.status == "rejected"
    assert await repo.confirm(scope(MANAGER), rejected.proposal_id, rejected.digest) == rejected
    await repo.propose(scope(MANAGER), uuid4(), uuid4(), body)
    assert len(await repo.list(scope(MANAGER))) == 20
    applied = await repo.confirm(scope(MANAGER), proposals[-1].proposal_id, proposals[-1].digest)
    assert applied.status == "applied"


@pytest.mark.parametrize(
    "guard", ["unpaid", "payment", "amount", "reservation", "shipment", "oversize"]
)
async def test_creation_guards_never_persist_unexecutable_proposals(
    guard: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    if guard == "shipment":
        await PostgresFulfillmentRepository(factory).dispatch(
            scope(MANAGER),
            order.order_id,
            DispatchInput(client_request_id=uuid4(), carrier="顺丰", tracking_number="EXISTING"),
            uuid4(),
        )
    else:
        async with factory.begin() as session:
            if guard == "unpaid":
                await session.execute(
                    update(OrderRow)
                    .where(OrderRow.id == order.order_id)
                    .values(status="pending_payment")
                )
            elif guard in {"payment", "amount"}:
                values: dict[str, object] = (
                    {"state": "review"} if guard == "payment" else {"amount_minor": 1}
                )
                await session.execute(
                    update(PaymentRow).where(PaymentRow.order_id == order.order_id).values(**values)
                )
            else:
                checkout = await session.get(CheckoutRow, (MANAGER.tenant_id, order.order_id))
                assert checkout
                if guard == "reservation":
                    checkout.reservation_status = "held"
                else:
                    checkout.items = [{**checkout.items[0], "name": "超" * 30000}]
    with pytest.raises(PurchaseError) as failure:
        await PostgresDispatchProposalRepository(factory).propose(
            scope(MANAGER),
            uuid4(),
            uuid4(),
            DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123"),
        )
    assert failure.value.code == (
        "PURCHASE_CAPACITY" if guard == "oversize" else "ORDER_STATE_CONFLICT"
    )
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(DispatchProposalRow)) == 0


async def test_total_capacity_includes_finished_history(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    body = DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123")
    proposal = await repo.propose(scope(MANAGER), uuid4(), uuid4(), body)
    await repo.reject(scope(MANAGER), proposal.proposal_id)
    async with factory.begin() as session:
        row = await session.get(DispatchProposalRow, (MANAGER.tenant_id, proposal.proposal_id))
        assert row
        fields = {
            column.name: getattr(row, column.name)
            for column in DispatchProposalRow.__table__.columns
        }
        for _ in range(10):
            count = 999 if _ == 0 else 1000
            await session.execute(
                insert(DispatchProposalRow),
                [
                    {
                        **fields,
                        "id": uuid4(),
                        "client_request_id": uuid4(),
                        "execution_request_id": uuid4(),
                    }
                    for _ in range(count)
                ],
            )
    with pytest.raises(PurchaseError) as failure:
        await repo.propose(scope(MANAGER), uuid4(), uuid4(), body)
    assert failure.value.code == "PURCHASE_CAPACITY"
    assert await repo.propose(
        scope(MANAGER), proposal.client_request_id, uuid4(), body
    ) == await repo.get(scope(MANAGER), proposal.proposal_id)


@pytest.mark.parametrize("operation", ["confirm", "reject", "get", "list", "replay"])
async def test_expiry_is_durable_without_execution(
    operation: str, factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    body = DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123")
    proposal = await repo.propose(scope(MANAGER), uuid4(), uuid4(), body)
    async with factory.begin() as session:
        row = await session.get(DispatchProposalRow, (MANAGER.tenant_id, proposal.proposal_id))
        assert row
        row.created_at -= timedelta(minutes=20)
        row.expires_at -= timedelta(minutes=20)
    if operation == "confirm":
        result = await repo.confirm(scope(MANAGER), proposal.proposal_id, proposal.digest)
    elif operation == "reject":
        result = await repo.reject(scope(MANAGER), proposal.proposal_id)
    elif operation == "list":
        result = (await repo.list(scope(MANAGER)))[0]
    elif operation == "replay":
        result = await repo.propose(scope(MANAGER), proposal.client_request_id, uuid4(), body)
    else:
        result = await repo.get(scope(MANAGER), proposal.proposal_id)
    assert result.status == "expired" and result.finished_at and result.result is None
    assert await repo.get(scope(MANAGER), proposal.proposal_id) == result


async def test_bad_digest_and_duplicate_creation_do_not_dispatch(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    body = DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123")
    request_id = uuid4()
    first, second = await asyncio.gather(
        *[repo.propose(scope(MANAGER), request_id, uuid4(), body) for _ in range(2)]
    )
    assert first == second
    for digest, code in [("f" * 64, "PURCHASE_CONFLICT"), ("bad", "INVALID_PURCHASE")]:
        with pytest.raises(PurchaseError) as failure:
            await repo.confirm(scope(MANAGER), first.proposal_id, digest)
        assert failure.value.code == code
    assert (await repo.get(scope(MANAGER), first.proposal_id)).status == "pending"
