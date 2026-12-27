import asyncio
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from ecommerce_agent.commerce.dispatch_proposals import (
    ConfirmDispatchBatchInput,
    ConfirmedDispatchItem,
    DispatchBatchInput,
    DispatchProposal,
    DispatchProposalService,
    PreparedDispatchItem,
)
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.dispatch_proposal_models import DispatchProposalRow
from ecommerce_agent.infrastructure.database.dispatch_proposals import (
    PostgresDispatchProposalRepository,
)
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from tests.integration.commerce.test_fulfillment import paid_order as _paid_order
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def paid_order(factory: Any, service: Any) -> Any:
    from ecommerce_agent.infrastructure.database.models import OrderRow
    from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
    from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow

    async with factory.begin() as session:
        original = await session.scalar(select(OrderRow))
        if original is None:
            pass
        else:
            checkout = await session.get(CheckoutRow, (MANAGER.tenant_id, original.id))
            payment = await session.scalar(
                select(PaymentRow).where(PaymentRow.order_id == original.id)
            )
            order_id = uuid4()
            fields = {c.name: getattr(original, c.name) for c in OrderRow.__table__.columns}
            fields.update(id=order_id, order_no="BATCH-" + uuid4().hex)
            row = OrderRow(**fields)
            session.add(row)
            await session.flush()
            fields = {c.name: getattr(checkout, c.name) for c in CheckoutRow.__table__.columns}
            fields["order_id"] = order_id
            session.add(CheckoutRow(**fields))
            await session.flush()
            fields = {c.name: getattr(payment, c.name) for c in PaymentRow.__table__.columns}
            fields.update(
                id=uuid4(), order_id=order_id, request_id=uuid4(), transaction_id=uuid4().hex
            )
            session.add(PaymentRow(**fields))
            from types import SimpleNamespace

            return (None, SimpleNamespace(order_id=order_id), None)
    return await _paid_order(factory, service)


async def test_synthetic_replay_concurrency_amend_and_batch_confirm(
    factory: Any, service: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, first, _ = await paid_order(factory, service)
    _, second, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    svc = DispatchProposalService(repo)
    workflow, trace = (uuid4(), uuid4())
    body = DispatchBatchInput.model_validate(
        {"order_ids": [first.order_id, second.order_id], "carrier": "SF", "revision": 1}
    )

    async def prepare(input: Any = body) -> Any:
        return await svc.propose_batch(
            actor=MANAGER, trace_id=trace, workflow_id=workflow, input=input
        )

    a, b = await asyncio.gather(prepare(), prepare())
    assert a == b
    proposals = [proposal(i) for i in a.items]
    assert all(
        p and p.input.tracking_number == "SYNTH-" + p.proposal_id.hex.upper() for p in proposals
    )
    assert len({p.input.tracking_number for p in proposals}) == 2
    changed = await prepare(body.model_copy(update={"carrier": "ZTO", "revision": 2}))
    assert all(
        (
            proposal(i).proposal_id != p.proposal_id
            for i, p in zip(changed.items, proposals, strict=True)
        )
    )
    assert [(await repo.get(scope(MANAGER), p.proposal_id)).status for p in proposals] == [
        "stale",
        "stale",
    ]
    assert all(proposal(i).status == "stale" for i in (await prepare()).items)
    result = await svc.confirm_batch(
        actor=MANAGER,
        input=ConfirmDispatchBatchInput.model_validate(
            {
                "items": [
                    {"proposal_id": proposal(i).proposal_id, "digest": proposal(i).digest}
                    for i in changed.items
                ]
            }
        ),
    )
    assert result.applied_count == 2
    assert result == await svc.confirm_batch(
        actor=MANAGER,
        input=ConfirmDispatchBatchInput.model_validate(
            {
                "items": [
                    {"proposal_id": proposal(i).proposal_id, "digest": proposal(i).digest}
                    for i in changed.items
                ]
            }
        ),
    )
    import ecommerce_agent.infrastructure.database.dispatch_proposals as module

    def unexpected_reservation() -> None:
        pytest.fail("applied preparation replay must retain the original UUID and waybill")

    # Both orders are already shipped. Preparation replay still resolves each
    # existing request before eligibility checks and cannot reserve any new ID.
    with monkeypatch.context() as replay_patch:
        replay_patch.setattr(module, "uuid4", unexpected_reservation)
        replay = await prepare(body.model_copy(update={"carrier": "ZTO", "revision": 2}))
    assert [i.status for i in replay.items] == ["prepared", "prepared"]
    assert [proposal(i) for i in replay.items] == [proposal(i) for i in result.items]
    assert [proposal(i).input.tracking_number for i in replay.items] == [
        proposal(i).input.tracking_number for i in changed.items
    ]
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(DispatchProposalRow)) == 4


async def test_dispatchable_filter_checks_prerequisites_before_pagination(
    factory: Any, service: Any
) -> None:
    _, first, _ = await paid_order(factory, service)
    _, second, _ = await paid_order(factory, service)
    from ecommerce_agent.infrastructure.database.payment_models import PaymentRow

    async with factory.begin() as session:
        payment = await session.scalar(
            select(PaymentRow).where(PaymentRow.order_id == first.order_id)
        )
        payment.amount_minor += 1
    repo = PostgresFulfillmentRepository(factory)
    assert len((await repo.orders(scope(MANAGER))).items) == 2
    page = await repo.orders(scope(MANAGER), dispatchable_only=True)
    assert [i.order_id for i in page.items] == [second.order_id]


async def test_batch_partial_failure_cancellation_and_unknown_recovery(
    factory: Any, service: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ecommerce_agent.commerce.purchasing import PurchaseError
    from ecommerce_agent.infrastructure.database.models import ShipmentRow
    from ecommerce_agent.infrastructure.database.purchasing_models import PurchaseReceiptRow

    _, first, _ = await paid_order(factory, service)
    _, second, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    svc = DispatchProposalService(repo)
    batch = await svc.propose_batch(
        actor=MANAGER,
        trace_id=uuid4(),
        workflow_id=uuid4(),
        input=DispatchBatchInput.model_validate(
            {"order_ids": [first.order_id, second.order_id], "carrier": "SF", "revision": 1}
        ),
    )
    async with factory.begin() as session:
        session.add(
            PurchaseReceiptRow(
                tenant_id=MANAGER.tenant_id,
                customer_id=MANAGER.customer_id,
                actor_subject=MANAGER.subject,
                request_id=uuid4(),
                kind="cancel",
                fingerprint="b" * 64,
                result={"order_id": str(second.order_id)},
                created_at=proposal(batch.items[0]).created_at,
            )
        )
    confirm_input = ConfirmDispatchBatchInput.model_validate(
        {
            "items": [
                {"proposal_id": proposal(i).proposal_id, "digest": proposal(i).digest}
                for i in batch.items
            ]
        }
    )
    result = await svc.confirm_batch(actor=MANAGER, input=confirm_input)
    assert [i.status for i in result.items] == ["applied", "failed"]
    assert proposal(result.items[1]).status == "stale"
    assert (result.applied_count, result.failed_count, result.unknown_count) == (1, 1, 0)
    assert not (
        await PostgresFulfillmentRepository(factory).orders(scope(MANAGER), dispatchable_only=True)
    ).items
    original = repo.confirm

    async def lost_response(*args: Any) -> Any:
        await original(*args)
        raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")

    monkeypatch.setattr(repo, "confirm", lost_response)
    unknown = await svc.confirm_batch(
        actor=MANAGER,
        input=ConfirmDispatchBatchInput.model_validate({"items": confirm_input.items[:1]}),
    )
    assert unknown.unknown_count == 1 and unknown.applied_count == 0
    recovered = await repo.get(scope(MANAGER), proposal(batch.items[0]).proposal_id)
    assert recovered.status == "applied"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 1


async def test_batch_preflight_checks_every_owner_and_current_role_before_writes(
    factory: Any, service: Any
) -> None:
    from sqlalchemy import update

    from ecommerce_agent.commerce.purchasing import PurchaseError
    from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow, ShipmentRow

    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    svc = DispatchProposalService(repo)
    prepared = await svc.propose_batch(
        actor=MANAGER,
        trace_id=uuid4(),
        workflow_id=uuid4(),
        input=DispatchBatchInput.model_validate(
            {"order_ids": [order.order_id], "carrier": "SF", "revision": 1}
        ),
    )
    p = proposal(prepared.items[0])
    for invalid_id in (uuid4(),):
        with pytest.raises(PurchaseError) as error:
            await svc.confirm_batch(
                actor=MANAGER,
                input=ConfirmDispatchBatchInput.model_validate(
                    {
                        "items": [
                            {"proposal_id": p.proposal_id, "digest": p.digest},
                            {"proposal_id": invalid_id, "digest": "a" * 64},
                        ]
                    }
                ),
            )
        assert error.value.code == "PURCHASE_NOT_FOUND"
        assert (await repo.get(scope(MANAGER), p.proposal_id)).status == "pending"
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
            )
            .values(is_active=False)
        )
    with pytest.raises(PurchaseError) as error:
        await svc.confirm_batch(
            actor=MANAGER,
            input=ConfirmDispatchBatchInput.model_validate(
                {"items": [{"proposal_id": p.proposal_id, "digest": p.digest}]}
            ),
        )
    assert error.value.code == "PURCHASE_FORBIDDEN"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 0


async def test_amend_only_same_workflow_order_and_preserve_applied(
    factory: Any, service: Any
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    svc = DispatchProposalService(repo)
    workflow = uuid4()

    async def prepare(flow: Any, carrier: Any, revision: Any) -> Any:
        return (
            await svc.propose_batch(
                actor=MANAGER,
                trace_id=uuid4(),
                workflow_id=flow,
                input=DispatchBatchInput.model_validate(
                    {"order_ids": [order.order_id], "carrier": carrier, "revision": revision}
                ),
            )
        ).items[0]

    first = await prepare(workflow, "SF", 1)
    other = await prepare(uuid4(), "OTHER", 1)
    conflict = await prepare(workflow, "ZTO", 1)
    assert conflict.status == "failed" and conflict.error_code == "PURCHASE_CONFLICT"
    revised = await prepare(workflow, "ZTO", 2)
    assert (await repo.get(scope(MANAGER), proposal(first).proposal_id)).status == "stale"
    assert (await repo.get(scope(MANAGER), proposal(other).proposal_id)).status == "pending"
    applied = await repo.confirm(
        scope(MANAGER), proposal(revised).proposal_id, proposal(revised).digest
    )
    assert (await prepare(workflow, "THIRD", 3)).status == "failed"
    assert await repo.get(scope(MANAGER), applied.proposal_id) == applied


async def test_dispatchable_filter_matches_blocking_aftersales_payment_and_shipment(
    factory: Any, service: Any
) -> None:
    from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow
    from ecommerce_agent.infrastructure.database.models import OrderRow, ShipmentRow
    from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
    from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow

    orders = [(await paid_order(factory, service))[1] for _ in range(7)]
    async with factory.begin() as session:
        rows = [await session.get(OrderRow, (MANAGER.tenant_id, o.order_id)) for o in orders]
        payments = [
            await session.scalar(select(PaymentRow).where(PaymentRow.order_id == o.order_id))
            for o in orders
        ]
        rows[0].status = "processing"
        rows[1].currency = "USD"
        payments[2].state = "review"
        checkout = await session.get(CheckoutRow, (MANAGER.tenant_id, orders[3].order_id))
        checkout.reservation_status = "held"
        session.add(
            ShipmentRow(
                tenant_id=MANAGER.tenant_id,
                id=uuid4(),
                order_id=orders[4].order_id,
                carrier="SF",
                tracking_number="ALREADY",
                status="label_created",
                created_at=rows[4].created_at,
            )
        )
        session.add(
            AfterSaleRow(
                tenant_id=MANAGER.tenant_id,
                id=uuid4(),
                order_id=orders[5].order_id,
                payment_id=payments[5].id,
                customer_id=MANAGER.customer_id,
                actor_subject=MANAGER.subject,
                order_no=rows[5].order_no,
                status="requested",
                amount_minor=payments[5].amount_minor,
                currency="CNY",
                reason="test",
                items=checkout.items,
                return_required=False,
                restocked=False,
                version=1,
                created_at=rows[5].created_at,
                updated_at=rows[5].created_at,
            )
        )
    page = await PostgresFulfillmentRepository(factory).orders(
        scope(MANAGER), dispatchable_only=True
    )
    assert [i.order_id for i in page.items] == [orders[6].order_id]


async def test_dispatchable_eligible_pages_are_full_after_filtering(
    factory: Any, service: Any
) -> None:
    from ecommerce_agent.infrastructure.database.models import OrderRow

    orders = [(await paid_order(factory, service))[1] for _ in range(24)]
    async with factory.begin() as session:
        for order in orders[:3]:
            row = await session.get(OrderRow, (MANAGER.tenant_id, order.order_id))
            row.status = "processing"
    repo = PostgresFulfillmentRepository(factory)
    first = await repo.orders(scope(MANAGER), dispatchable_only=True)
    assert len(first.items) == 20 and first.has_more and first.next_cursor
    # The original keyset remains valid if its anchor is dispatched between pages.
    async with factory.begin() as session:
        anchor = await session.get(OrderRow, (MANAGER.tenant_id, first.items[-1].order_id))
        anchor.status = "shipped"
    second = await repo.orders(scope(MANAGER), first.next_cursor, dispatchable_only=True)
    assert len(second.items) == 1 and (not second.has_more) and (second.next_cursor is None)
    assert {i.order_id for i in first.items + second.items} == {i.order_id for i in orders[3:]}


async def test_mid_batch_role_revocation_preserves_committed_first_and_fails_closed(
    factory: Any, service: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import update

    from ecommerce_agent.commerce.purchasing import PurchaseError
    from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow, ShipmentRow

    orders = [(await paid_order(factory, service))[1] for _ in range(2)]
    repo = PostgresDispatchProposalRepository(factory)
    svc = DispatchProposalService(repo)
    batch = await svc.propose_batch(
        actor=MANAGER,
        trace_id=uuid4(),
        workflow_id=uuid4(),
        input=DispatchBatchInput.model_validate(
            {"order_ids": [o.order_id for o in orders], "carrier": "SF", "revision": 1}
        ),
    )
    original = repo.confirm

    async def revoke_after_first(*args: Any) -> Any:
        result = await original(*args)
        async with factory.begin() as session:
            await session.execute(
                update(CatalogMembershipRow)
                .where(
                    CatalogMembershipRow.customer_id == MANAGER.customer_id,
                    CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                )
                .values(is_active=False)
            )
        return result

    monkeypatch.setattr(repo, "confirm", revoke_after_first)
    with pytest.raises(PurchaseError) as error:
        await svc.confirm_batch(
            actor=MANAGER,
            input=ConfirmDispatchBatchInput.model_validate(
                {
                    "items": [
                        {"proposal_id": proposal(i).proposal_id, "digest": proposal(i).digest}
                        for i in batch.items
                    ]
                }
            ),
        )
    assert error.value.code == "PURCHASE_FORBIDDEN"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 1
        rows = list(
            await session.scalars(
                select(DispatchProposalRow).order_by(DispatchProposalRow.created_at)
            )
        )
        assert [r.status for r in rows] == ["applied", "pending"]


def proposal(item: PreparedDispatchItem | ConfirmedDispatchItem) -> DispatchProposal:
    assert item.proposal is not None
    return item.proposal


async def test_synthetic_replay_reserves_no_new_uuid_and_digest_binds_persisted_waybill(
    factory: Any,
    service: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ecommerce_agent.infrastructure.database.dispatch_proposals as module
    from ecommerce_agent.infrastructure.database.purchasing import _digest

    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    svc = DispatchProposalService(repo)
    workflow = uuid4()
    trace = uuid4()
    body = DispatchBatchInput.model_validate(
        {"order_ids": [order.order_id], "carrier": "SF", "revision": 1}
    )
    initial = await svc.propose_batch(
        actor=MANAGER, trace_id=trace, workflow_id=workflow, input=body
    )
    p = proposal(initial.items[0])

    def unexpected_reservation() -> None:
        pytest.fail("a replay must not reserve another proposal UUID or tracking number")

    monkeypatch.setattr(module, "uuid4", unexpected_reservation)
    assert (
        await svc.propose_batch(actor=MANAGER, trace_id=trace, workflow_id=workflow, input=body)
        == initial
    )
    async with factory() as session:
        row = await session.get(DispatchProposalRow, (MANAGER.tenant_id, p.proposal_id))
        assert row is not None
        assert row.input_snapshot["tracking_number"] == p.input.tracking_number
        assert row.input_snapshot["_synthetic_revision"] == 1
        assert row.digest == _digest(
            {
                "version": 1,
                "id": str(p.proposal_id),
                "input": row.input_snapshot,
                "order": row.order_snapshot,
                "expires_at": row.expires_at.isoformat(),
            }
        )
    assert "_synthetic_revision" not in p.model_dump_json()


async def test_first_synthetic_revision_invalidates_only_same_workflow_legacy_pending(
    factory: Any,
    service: Any,
) -> None:
    from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalInput

    _, order, _ = await paid_order(factory, service)
    repo = PostgresDispatchProposalRepository(factory)
    workflow = uuid4()
    body = DispatchProposalInput(order_id=order.order_id, carrier="SF", tracking_number="LEGACY")
    old = await repo.propose(scope(MANAGER), uuid4(), uuid4(), body, source_run_id=workflow)
    other = await repo.propose(scope(MANAGER), uuid4(), uuid4(), body, source_run_id=uuid4())
    batch = await DispatchProposalService(repo).propose_batch(
        actor=MANAGER,
        trace_id=uuid4(),
        workflow_id=workflow,
        input=DispatchBatchInput.model_validate(
            {"order_ids": [order.order_id], "carrier": "SF", "revision": 1}
        ),
    )
    assert batch.items[0].status == "prepared"
    assert (await repo.get(scope(MANAGER), old.proposal_id)).status == "stale"
    assert (await repo.get(scope(MANAGER), other.proposal_id)).status == "pending"
