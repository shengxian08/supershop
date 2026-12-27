import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.cart_proposals import (
    CartProposal,
    CartProposalInput,
    CartProposalSnapshot,
)
from ecommerce_agent.commerce.purchasing import CartChange, PurchaseError, PurchaseScope, scope
from ecommerce_agent.infrastructure.database.cart_proposal_models import CartProposalRow
from ecommerce_agent.infrastructure.database.cart_proposals import PostgresCartProposalRepository
from ecommerce_agent.infrastructure.database.models import ProductRow
from ecommerce_agent.infrastructure.database.purchasing_models import PurchaseCartRow
from ecommerce_agent.security.actor import ActorContext
from tests.integration.commerce.test_purchasing import stocked
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_clear_expired_covers_all_history_and_preserves_active_other_owners_and_receipts(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    applied = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(
        product_id=product, quantity=2,
    ))
    applied = await repo.confirm(who, applied.proposal_id, applied.digest)
    active = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(
        product_id=product, quantity=3,
    ))
    stale = await repo.propose(who, uuid4(), uuid4(), active.input)
    async with factory.begin() as session:
        await session.execute(update(CartProposalRow).where(
            CartProposalRow.id == stale.proposal_id,
        ).values(status="stale", finished_at=func.clock_timestamp()))
    stale = await repo.get(who, stale.proposal_id)
    expired = []
    for index in range(26):
        p = await repo.propose(who, uuid4(), uuid4(), active.input)
        expired.append(p)
        async with factory.begin() as session:
            clock = await session.scalar(select(func.clock_timestamp()))
            assert clock is not None
            cutoff = clock - timedelta(hours=1)
            await session.execute(update(CartProposalRow).where(
                CartProposalRow.id == p.proposal_id,
            ).values(status="expired" if index % 2 else "pending",
                     created_at=cutoff - timedelta(minutes=15), expires_at=cutoff,
                     finished_at=cutoff if index % 2 else None))
    before = await purchasing.cart(who)
    summary = await repo.expired_summary(who)
    assert summary.expired_count == 26
    for actor in (
        ActorContext(FOREIGN.tenant_id, MANAGER.customer_id, MANAGER.subject),
        ActorContext(MANAGER.tenant_id, EDITOR.customer_id, MANAGER.subject),
        ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "another-subject"),
    ):
        assert (await repo.expired_summary(scope(actor))).expired_count == 0
        assert (await repo.clear_expired(scope(actor))).cleared_count == 0
    assert (await repo.clear_expired(who, summary.cutoff)).cleared_count == 26
    assert (await repo.clear_expired(who)).cleared_count == 0
    assert (await repo.expired_summary(who)).expired_count == 0
    assert await repo.get(who, active.proposal_id) == active
    assert await repo.get(who, stale.proposal_id) == stale
    assert await repo.get(who, applied.proposal_id) == applied
    assert await purchasing.cart(who) == before
    assert (await purchasing.inventory(who, product)).reserved == 0
    async with factory() as session:
        rows = (await session.scalars(select(CartProposalRow).where(
            CartProposalRow.id.in_([p.proposal_id for p in expired]),
        ))).all()
        assert len(rows) == 26 and all(row.status == "rejected" for row in rows)
    first = expired[0]
    assert (await repo.confirm(who, first.proposal_id, first.digest)).status == "rejected"
    assert (await repo.propose(
        who, first.client_request_id, uuid4(), first.input,
    )).status == "rejected"


async def test_clear_expired_does_not_interrupt_concurrent_confirmation_of_active_proposal(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    expired = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(
        product_id=product, quantity=2,
    ))
    active = await repo.propose(who, uuid4(), uuid4(), expired.input)
    async with factory.begin() as session:
        clock = await session.scalar(select(func.clock_timestamp()))
        assert clock is not None
        cutoff = clock - timedelta(hours=1)
        await session.execute(update(CartProposalRow).where(
            CartProposalRow.id == expired.proposal_id,
        ).values(created_at=cutoff - timedelta(minutes=15), expires_at=cutoff))
    cleared, confirmed = await asyncio.gather(
        repo.clear_expired(who), repo.confirm(who, active.proposal_id, active.digest),
    )
    assert cleared.cleared_count == 1 and confirmed.status == "applied"
    assert (await purchasing.cart(who)).items[0].quantity == 2
    assert (await repo.get(who, expired.proposal_id)).status == "rejected"


async def test_cleanup_preview_cutoff_preserves_proposals_expiring_after_confirmation_preview(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    first = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(
        product_id=product, quantity=2,
    ))
    later = await repo.propose(who, uuid4(), uuid4(), first.input)
    async with factory.begin() as session:
        clock = await session.scalar(select(func.clock_timestamp()))
        assert clock is not None
        cutoff = clock - timedelta(hours=1)
        await session.execute(update(CartProposalRow).where(
            CartProposalRow.id == first.proposal_id,
        ).values(created_at=cutoff - timedelta(minutes=15), expires_at=cutoff))
    summary = await repo.expired_summary(who)
    assert summary.expired_count == 1
    async with factory.begin() as session:
        later_expiry = summary.cutoff + timedelta(microseconds=1)
        await session.execute(update(CartProposalRow).where(
            CartProposalRow.id == later.proposal_id,
        ).values(created_at=later_expiry - timedelta(minutes=15), expires_at=later_expiry,
                 status="expired", finished_at=later_expiry))
    assert (await repo.expired_summary(who)).expired_count == 2
    with pytest.raises(PurchaseError) as error:
        await repo.clear_expired(who, summary.cutoff + timedelta(days=1))
    assert error.value.code == "INVALID_PURCHASE"
    assert (await repo.clear_expired(who, summary.cutoff)).cleared_count == 1
    assert (await repo.get(who, later.proposal_id)).status == "expired"
    assert (await repo.expired_summary(who)).expired_count == 1
    assert not (await purchasing.cart(who)).items


@pytest.mark.parametrize("status", ["pending", "expired", "stale"])
async def test_discard_unexecuted_proposal_hides_it_but_retains_idempotency_and_never_changes_cart(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, status: str,
) -> None:
    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    request, trace = uuid4(), uuid4()
    proposal_input = CartProposalInput(product_id=product, quantity=2)
    proposal = await repo.propose(who, request, trace, proposal_input)
    if status != "pending":
        async with factory.begin() as session:
            await session.execute(
                update(CartProposalRow).where(CartProposalRow.id == proposal.proposal_id)
                .values(status=status, finished_at=func.clock_timestamp())
            )
    before = await purchasing.cart(who)
    discarded = await repo.reject(who, proposal.proposal_id)
    assert discarded.status == "rejected"
    assert await repo.list(who) == ()
    assert await repo.get(who, proposal.proposal_id) == discarded
    assert await repo.propose(who, request, trace, proposal_input) == discarded
    assert await repo.confirm(who, proposal.proposal_id, proposal.digest) == discarded
    assert await purchasing.cart(who) == before
    assert (await purchasing.inventory(who, product)).reserved == 0


async def test_discard_never_reverses_an_already_applied_proposal(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    proposal = await repo.propose(
        who, uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=2),
    )
    applied = await repo.confirm(who, proposal.proposal_id, proposal.digest)
    before = await purchasing.cart(who)
    assert await repo.reject(who, proposal.proposal_id) == applied
    assert await purchasing.cart(who) == before
    assert any(item.proposal_id == proposal.proposal_id for item in await repo.list(who))


async def test_discard_and_confirm_serialize_to_one_terminal_outcome(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    proposal = await repo.propose(
        who, uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=2),
    )
    confirmed, discarded = await asyncio.gather(
        repo.confirm(who, proposal.proposal_id, proposal.digest),
        repo.reject(who, proposal.proposal_id),
    )
    assert confirmed == discarded
    cart = await purchasing.cart(who)
    assert confirmed.status in {"applied", "rejected"}
    if confirmed.status == "applied":
        assert cart.version == 1 and cart.items[0].quantity == 2
    else:
        assert not cart.items and cart.version == 0


async def test_propose_only_then_concurrent_confirm_changes_once(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchasing, product = await stocked(factory, service)
    who = scope(ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "cart-buyer"))
    repo = PostgresCartProposalRepository(factory)
    request, trace = uuid4(), uuid4()
    input = CartProposalInput(product_id=product, quantity=3)
    p = await repo.propose(who, request, trace, input)
    assert p.status == "pending" and p.snapshot.before_quantity == 0
    assert p.snapshot.product.unit_price_minor == 100
    assert p == await repo.propose(who, request, trace, input)
    assert not (await purchasing.cart(who)).items
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(PurchaseCartRow)) == 0
    results = await asyncio.gather(*(repo.confirm(who, p.proposal_id, p.digest) for _ in range(3)))
    assert all(result == results[0] for result in results)
    assert results[0].status == "applied" and results[0].result is not None
    assert results[0].result.quantity == 3 and results[0].result.cart_version == 1
    cart = await purchasing.cart(who)
    assert cart.version == 1 and cart.items[0].quantity == 3
    assert (await purchasing.inventory(scope(MANAGER), product)).reserved == 0


@pytest.mark.parametrize("change", ["cart", "price", "unpublish"])
async def test_changed_review_facts_are_stale_without_applying(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, change: str,
) -> None:
    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    p = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=3))
    if change == "cart":
        await purchasing.change_cart(who, CartChange(
            client_request_id=uuid4(), expected_version=0, product_id=product, quantity=1,
        ), uuid4())
    else:
        async with factory.begin() as session:
            await session.execute(update(ProductRow).where(ProductRow.id == product).values(
                **({"price_minor": 250} if change == "price" else {"is_active": False}),
            ))
    original = await purchasing.cart(who)
    result = await repo.confirm(who, p.proposal_id, p.digest)
    assert result.status == "stale" and result.result is None
    assert await purchasing.cart(who) == original


async def test_independent_owner_dimensions_digest_conflict_and_rejection(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchasing, product = await stocked(factory, service)
    actor = ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "buyer")
    who, repo = scope(actor), PostgresCartProposalRepository(factory)
    request = uuid4()
    input = CartProposalInput(product_id=product, quantity=2)
    p = await repo.propose(who, request, uuid4(), input)
    for other in (
        ActorContext(actor.tenant_id, actor.customer_id, "different"),
        ActorContext(actor.tenant_id, EDITOR.customer_id, actor.subject),
        ActorContext(FOREIGN.tenant_id, actor.customer_id, actor.subject),
    ):
        for operation in (
            repo.get(scope(other), p.proposal_id),
            repo.confirm(scope(other), p.proposal_id, p.digest),
            repo.reject(scope(other), p.proposal_id),
        ):
            with pytest.raises(PurchaseError) as error:
                await operation
            assert error.value.code == "PURCHASE_NOT_FOUND"
        assert await repo.list(scope(other)) == ()
    with pytest.raises(PurchaseError) as error:
        await repo.propose(who, request, uuid4(), input.model_copy(update={"quantity": 3}))
    assert error.value.code == "PURCHASE_CONFLICT"
    with pytest.raises(PurchaseError):
        await repo.confirm(who, p.proposal_id, "0" * 64)
    refused = await repo.reject(who, p.proposal_id)
    assert refused.status == "rejected"
    assert await repo.confirm(who, p.proposal_id, p.digest) == refused
    assert not (await purchasing.cart(who)).items


async def test_remove_unavailable_product_and_replay_keeps_fixed_result(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    await purchasing.change_cart(who, CartChange(
        client_request_id=uuid4(), expected_version=0, product_id=product, quantity=1,
    ), uuid4())
    async with factory.begin() as session:
        await session.execute(update(ProductRow).where(ProductRow.id == product)
                              .values(is_active=False))
    p = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=0))
    assert not p.snapshot.product.purchasable and p.snapshot.before_quantity == 1
    applied = await repo.confirm(who, p.proposal_id, p.digest)
    assert applied.result is not None and applied.result.quantity == 0
    assert not (await purchasing.cart(who)).items
    assert await PostgresCartProposalRepository(factory).confirm(
        who, p.proposal_id, p.digest,
    ) == applied
    with pytest.raises(PurchaseError):
        await repo.propose(who, uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=0))


async def test_post_flush_failure_rolls_back_cart_receipt_and_proposal(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ecommerce_agent.infrastructure.database.cart_proposals as module

    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    p = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=2))
    original = module._view

    def broken(row: CartProposalRow) -> CartProposal:
        if row.status == "applied":
            raise OSError("PRIVATE_AFTER_FLUSH")
        return original(row)

    with monkeypatch.context() as patch:
        patch.setattr(module, "_view", broken)
        with pytest.raises(PurchaseError) as error:
            await repo.confirm(who, p.proposal_id, p.digest)
        assert error.value.code == "PURCHASE_STORAGE_UNAVAILABLE"
    assert await repo.get(who, p.proposal_id) == p
    assert not (await purchasing.cart(who)).items
    applied = await repo.confirm(who, p.proposal_id, p.digest)
    assert applied.result is not None and applied.result.cart_version == 1


async def test_expiry_after_waiting_for_product_lock(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    p = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=2))
    async with factory.begin() as session:
        now = await repo._db._clock(session)
        await session.execute(update(CartProposalRow).values(expires_at=now + timedelta(seconds=1)))
    started = asyncio.Event()
    snapshot = repo._snapshot

    async def observed(
        session: AsyncSession, owner: PurchaseScope, input: CartProposalInput,
    ) -> CartProposalSnapshot:
        started.set()
        return await snapshot(session, owner, input)

    monkeypatch.setattr(repo, "_snapshot", observed)
    async with factory.begin() as held:
        await held.get(ProductRow, (who.tenant_id, product), with_for_update=True)
        task = asyncio.create_task(repo.confirm(who, p.proposal_id, p.digest))
        await asyncio.wait_for(started.wait(), timeout=2)
        await asyncio.sleep(1.1)
        assert not task.done()
    assert (await task).status == "expired"
    assert not (await purchasing.cart(who)).items


async def test_active_proposal_limit_and_restore_invalidation(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    from ecommerce_agent.operations.checkpoints.quarantine import quarantine_pending

    purchasing, product = await stocked(factory, service)
    who, repo = scope(MANAGER), PostgresCartProposalRepository(factory)
    proposals = [await repo.propose(who, uuid4(), uuid4(), CartProposalInput(
        product_id=product, quantity=i,
    )) for i in range(1, 21)]
    with pytest.raises(PurchaseError) as error:
        await repo.propose(
            who, uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=21),
        )
    assert error.value.code == "PURCHASE_CAPACITY"
    async with factory.begin() as session:
        counts = await quarantine_pending(await session.connection())
    assert counts["cart_proposals"] == 20
    p = proposals[0]
    assert (await repo.confirm(who, p.proposal_id, p.digest)).status == "rejected"
    assert not (await purchasing.cart(who)).items
