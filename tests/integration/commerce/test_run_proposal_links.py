from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.cart_proposals import CartProposalInput
from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalInput
from ecommerce_agent.commerce.proposals import ProposalError
from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.infrastructure.database.cart_proposals import PostgresCartProposalRepository
from ecommerce_agent.infrastructure.database.catalog_proposals import (
    PostgresCatalogProposalRepository,
)
from ecommerce_agent.infrastructure.database.dispatch_proposal_models import DispatchProposalRow
from ecommerce_agent.infrastructure.database.dispatch_proposals import (
    PostgresDispatchProposalRepository,
)
from ecommerce_agent.infrastructure.database.image_proposals import PostgresImageProposalRepository
from ecommerce_agent.infrastructure.database.models import (
    AgentSessionRow,
    CatalogMembershipRow,
    CatalogProposalRow,
    ImageProposalRow,
)
from ecommerce_agent.infrastructure.database.run_proposals import PostgresRunProposals
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.media.assets import AssetError, AssetScope
from ecommerce_agent.media.jobs import ImageJobInput
from ecommerce_agent.sessions.models import (
    FailureCategory,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
    StartedRun,
)
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_proposals import create_input
from tests.integration.commerce.test_proposals import scope as catalog_scope
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service
from tests.integration.sessions.test_session_store import command

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_catalog_source_is_saved_and_replay_cannot_reassign_it(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, request, run = PostgresCatalogProposalRepository(factory), uuid4(), uuid4()
    original = await repo.propose(
        catalog_scope(), request, uuid4(), create_input(), source_run_id=run
    )
    assert (
        await repo.propose(catalog_scope(), request, uuid4(), create_input(), source_run_id=run)
        == original
    )
    with pytest.raises(ProposalError) as error:
        await repo.propose(catalog_scope(), request, uuid4(), create_input(), source_run_id=uuid4())
    assert error.value.code == "PROPOSAL_REQUEST_CONFLICT"
    async with factory() as session:
        assert (
            await session.scalar(
                select(CatalogProposalRow.source_run_id).where(
                    CatalogProposalRow.id == original.proposal_id
                )
            )
            == run
        )


async def test_image_source_is_saved_before_any_billable_confirmation(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, request, run = PostgresImageProposalRepository(factory), uuid4(), uuid4()
    who = AssetScope(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "")
    body = ImageJobInput(prompt="private image requirements")
    original = await repo.propose(who, request, uuid4(), body, "image-test", source_run_id=run)
    assert original.job_id is None
    assert (
        await repo.propose(who, request, uuid4(), body, "image-test", source_run_id=run) == original
    )
    with pytest.raises(AssetError):
        await repo.propose(who, request, uuid4(), body, "image-test")
    async with factory() as session:
        assert (
            await session.scalar(
                select(ImageProposalRow.source_run_id).where(
                    ImageProposalRow.id == original.proposal_id
                )
            )
            == run
        )


async def test_dispatch_source_is_saved_with_proposal(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo, request, run = PostgresDispatchProposalRepository(factory), uuid4(), uuid4()
    body = DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123")
    original = await repo.propose(scope(MANAGER), request, uuid4(), body, source_run_id=run)
    assert original.result is None
    assert await repo.propose(scope(MANAGER), request, uuid4(), body, source_run_id=run) == original
    with pytest.raises(PurchaseError):
        await repo.propose(scope(MANAGER), request, uuid4(), body, source_run_id=uuid4())
    async with factory() as session:
        assert (
            await session.scalar(
                select(DispatchProposalRow.source_run_id).where(
                    DispatchProposalRow.id == original.proposal_id
                )
            )
            == run
        )


async def owned_run(factory: async_sessionmaker[AsyncSession]) -> UUID:
    who = scope(MANAGER)
    started = await PostgresSessionStore(factory, run_timeout_seconds=30).begin_run(
        command(SessionOwner(who.tenant_id, who.customer_id, who.subject))
    )
    assert isinstance(started, StartedRun)
    return started.run.run_id


async def test_mixed_pages_exact_owner_expiry_and_failed_run(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    run = await owned_run(factory)
    catalog = PostgresCatalogProposalRepository(factory)
    first = await catalog.propose(
        catalog_scope(), uuid4(), uuid4(), create_input(), source_run_id=run
    )
    images = PostgresImageProposalRepository(factory)
    who = AssetScope(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "")
    image = await images.propose(
        who,
        uuid4(),
        uuid4(),
        ImageJobInput(prompt="PRIVATE_REQUIREMENTS"),
        "image-test",
        source_run_id=run,
    )
    _, order, product = await paid_order(factory, service)
    cart = await PostgresCartProposalRepository(factory).propose(
        scope(MANAGER), uuid4(), uuid4(), CartProposalInput(product_id=product, quantity=1),
        source_run_id=run,
    )
    dispatch = await PostgresDispatchProposalRepository(factory).propose(
        scope(MANAGER),
        uuid4(),
        uuid4(),
        DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123"),
        source_run_id=run,
    )
    # Completed rows allow testing a mixed history beyond each recent pending-list bound.
    for _ in range(20):
        proposal = await catalog.propose(
            catalog_scope(), uuid4(), uuid4(), create_input(), source_run_id=run
        )
        await catalog.reject(catalog_scope(), proposal.proposal_id)
    async with factory.begin() as session:
        await session.execute(
            update(CatalogProposalRow)
            .where(CatalogProposalRow.id == first.proposal_id)
            .values(
                created_at=first.created_at - timedelta(days=2),
                expires_at=first.created_at - timedelta(days=1),
            )
        )
    reader = PostgresRunProposals(factory)
    page = await reader.read(scope(MANAGER), run)
    assert len(page.items) == 20 and page.has_more and page.next_cursor
    assert page.items[0].proposal_id == first.proposal_id and page.items[0].status == "expired"
    rest = await reader.read(scope(MANAGER), run, page.next_cursor)
    all_items = page.items + rest.items
    assert len(all_items) == 24 and len({(p.kind, p.proposal_id) for p in all_items}) == 24
    assert {p.kind for p in all_items} == {"cart", "catalog", "image", "dispatch"}
    assert not rest.has_more and rest.next_cursor is None
    assert "PRIVATE_REQUIREMENTS" not in page.model_dump_json()
    assert set(page.items[0].model_dump()) == {
        "kind",
        "proposal_id",
        "status",
        "created_at",
        "expires_at",
    }
    owner = SessionOwner(who.tenant_id, who.customer_id, who.subject)
    await PostgresSessionStore(factory, run_timeout_seconds=30).finish_run(
        owner,
        FinishRunCommand(
            run_id=run,
            status=RunStatus.FAILED,
            model_step_count=2,
            tool_call_count=3,
            failure_category=FailureCategory.MODEL_PROVIDER_FAILED,
        ),
    )
    assert (await PostgresRunProposals(factory).read(scope(MANAGER), run)).items == page.items
    # A downgrade keeps owned non-dispatch references, including on later pages.
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(CatalogMembershipRow.customer_id == MANAGER.customer_id)
            .values(role="catalog_editor")
        )
    editor = await reader.read(scope(MANAGER), run)
    assert all(p.kind != "dispatch" for p in editor.items)
    with pytest.raises(PurchaseError) as error:
        await reader.read(scope(MANAGER), run, f"dispatch:{dispatch.proposal_id}")
    assert error.value.code == "PURCHASE_NOT_FOUND"
    assert image.proposal_id in {p.proposal_id for p in editor.items}
    async with factory.begin() as session:
        await session.execute(update(CatalogMembershipRow).values(is_active=False))
    customer = await reader.read(scope(MANAGER), run)
    assert customer.access_role is None
    assert [(p.kind, p.proposal_id) for p in customer.items] == [("cart", cart.proposal_id)]
    with pytest.raises(PurchaseError) as inaccessible:
        await reader.read(scope(MANAGER), run, f"image:{image.proposal_id}")
    assert inaccessible.value.code == "PURCHASE_NOT_FOUND"


@pytest.mark.parametrize(
    "boundary",
    [
        "tenant",
        "customer",
        "subject",
        "revoked",
        "missing_run",
        "other_run_cursor",
        "malformed_cursor",
    ],
)
async def test_run_reference_access_boundaries(
    factory: async_sessionmaker[AsyncSession], boundary: str
) -> None:
    run = await owned_run(factory)
    repo = PostgresCatalogProposalRepository(factory)
    proposal = await repo.propose(
        catalog_scope(), uuid4(), uuid4(), create_input(), source_run_id=run
    )
    who = scope(MANAGER)
    cursor = None
    expected = "PURCHASE_FORBIDDEN"
    if boundary in {"tenant", "customer", "subject"}:
        if boundary == "subject":
            expected = "PURCHASE_NOT_FOUND"
        who = (
            replace(who, tenant_id=uuid4())
            if boundary == "tenant"
            else replace(who, customer_id=uuid4())
            if boundary == "customer"
            else replace(who, subject="other")
        )
    elif boundary == "revoked":
        async with factory.begin() as session:
            await session.execute(update(CatalogMembershipRow).values(is_active=False))
        customer_page = await PostgresRunProposals(factory).read(who, run)
        assert customer_page.access_role is None and customer_page.items == ()
        cursor, expected = f"catalog:{proposal.proposal_id}", "PURCHASE_NOT_FOUND"
    elif boundary == "missing_run":
        run, expected = uuid4(), "PURCHASE_NOT_FOUND"
    elif boundary == "other_run_cursor":
        run = await owned_run(factory)
        cursor, expected = f"catalog:{proposal.proposal_id}", "PURCHASE_NOT_FOUND"
    else:
        cursor, expected = "catalog:bad-secret-cursor", "INVALID_PURCHASE"
    with pytest.raises(PurchaseError) as error:
        await PostgresRunProposals(factory).read(who, run, cursor)
    assert error.value.code == expected


async def test_retention_keeps_business_proposal_but_removes_run_read_access(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    run = await owned_run(factory)
    repo = PostgresCatalogProposalRepository(factory)
    proposal = await repo.propose(
        catalog_scope(), uuid4(), uuid4(), create_input(), source_run_id=run
    )
    async with factory.begin() as session:
        await session.execute(
            delete(AgentSessionRow).where(AgentSessionRow.customer_id == MANAGER.customer_id)
        )
    assert await repo.get(catalog_scope(), proposal.proposal_id) == proposal
    with pytest.raises(PurchaseError) as error:
        await PostgresRunProposals(factory).read(scope(MANAGER), run)
    assert error.value.code == "PURCHASE_NOT_FOUND"
