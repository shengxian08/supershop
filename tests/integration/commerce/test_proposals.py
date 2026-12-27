import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.proposals import CatalogProposalInput, ProposalContent, ProposalError
from ecommerce_agent.infrastructure.database.catalog_proposals import (
    PostgresCatalogProposalRepository,
)
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    CatalogProposalRow,
    ProductAuditEventRow,
    ProductDraftRow,
    ProductRow,
)
from ecommerce_agent.modules.catalog.management import CatalogManagementError, CatalogScope
from ecommerce_agent.tools.adapters.propose_catalog_change import ProposedToolInput
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
)

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def scope() -> CatalogScope:
    assert MANAGER.subject is not None
    return CatalogScope(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject)


def create_input() -> CatalogProposalInput:
    return CatalogProposalInput(
        operation="create",
        sku="PROPOSED-SKU",
        content=ProposalContent(
            name="待确认商品", description="商品描述", price_minor=12300, currency="CNY", images=()
        ),
    )


async def test_propose_never_writes_product_and_confirmation_is_bound_idempotent(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    request_id = uuid4()
    proposal = await repo.propose(scope(), request_id, uuid4(), create_input())
    assert proposal.status == "pending" and proposal.result is None
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ProductRow)) == 0
    replay = await repo.propose(scope(), request_id, uuid4(), create_input())
    assert replay.proposal_id == proposal.proposal_id
    with pytest.raises(ProposalError) as caught:
        await repo.confirm(scope(), proposal.proposal_id, "0" * 64)
    assert caught.value.code == "PROPOSAL_CONTENT_MISMATCH"
    result = await repo.confirm(scope(), proposal.proposal_id, proposal.digest)
    assert result.status == "applied" and result.result is not None
    again = await repo.confirm(scope(), proposal.proposal_id, proposal.digest)
    assert again == result
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ProductRow)) == 1


async def test_model_null_category_replays_legacy_request_and_confirms_once(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    legacy_body = create_input().model_dump(mode="json")
    content = legacy_body["content"]
    assert isinstance(content, dict)
    content.pop("category")
    legacy = CatalogProposalInput.model_validate(legacy_body)
    model = ProposedToolInput.model_validate(
        {**legacy_body, "content": {**content, "category": None}}
    )
    request_id = uuid4()
    first = await repo.propose(scope(), request_id, uuid4(), legacy)
    replay = await repo.propose(scope(), request_id, uuid4(), model)
    assert replay.proposal_id == first.proposal_id
    result = await repo.confirm(scope(), first.proposal_id, first.digest)
    assert result.status == "applied" and result.result is not None
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ProductRow)) == 1


async def test_concurrent_confirm_and_reject_can_only_resolve_once(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    proposal = await repo.propose(scope(), uuid4(), uuid4(), create_input())
    results = await asyncio.gather(
        *(repo.confirm(scope(), proposal.proposal_id, proposal.digest) for _ in range(4))
    )
    assert all(result == results[0] for result in results)
    assert (await repo.reject(scope(), proposal.proposal_id)).status == "applied"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ProductAuditEventRow)) == 1


@pytest.mark.parametrize(
    "reason", ["expired", "rejected", "revoked", "foreign", "other_owner", "audit_failure"]
)
async def test_confirmation_denials_and_rollback_leave_no_product(
    factory: async_sessionmaker[AsyncSession], reason: str
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    proposal = await repo.propose(scope(), uuid4(), uuid4(), create_input())
    who = scope()
    if reason in {"foreign", "other_owner"}:
        actor = FOREIGN if reason == "foreign" else EDITOR
        assert actor.subject is not None
        who = CatalogScope(actor.tenant_id, actor.customer_id, actor.subject)
    if reason == "rejected":
        await repo.reject(scope(), proposal.proposal_id)
    async with factory.begin() as session:
        if reason == "expired":
            await session.execute(
                update(CatalogProposalRow).values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
        elif reason == "revoked":
            await session.execute(update(CatalogMembershipRow).values(is_active=False))
        elif reason == "audit_failure":
            await session.execute(
                text(
                    "ALTER TABLE product_audit_events ADD CONSTRAINT "
                    "test_reject_proposal_audit CHECK (false) NOT VALID"
                )
            )
    try:
        if reason in {"expired", "rejected"}:
            result = await repo.confirm(who, proposal.proposal_id, proposal.digest)
            assert result.status == reason
        else:
            with pytest.raises((ProposalError, CatalogManagementError)):
                await repo.confirm(who, proposal.proposal_id, proposal.digest)
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(ProductRow)) == 0
            assert await session.scalar(select(func.count()).select_from(ProductAuditEventRow)) == 0
            row = await session.get(CatalogProposalRow, (scope().tenant_id, proposal.proposal_id))
            assert row is not None and row.result_snapshot is None
            if reason == "audit_failure":
                assert row.status == "pending"
    finally:
        if reason == "audit_failure":
            async with factory.begin() as session:
                await session.execute(
                    text(
                        "ALTER TABLE product_audit_events DROP CONSTRAINT "
                        "test_reject_proposal_audit"
                    )
                )


async def test_old_version_proposal_becomes_stale_without_overwriting_newer_product(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    first = await repo.propose(scope(), uuid4(), uuid4(), create_input())
    created = await repo.confirm(scope(), first.proposal_id, first.digest)
    assert created.result is not None
    data = CatalogProposalInput(
        operation="publish", product_id=created.result.product_id, expected_version=1
    )
    one = await repo.propose(scope(), uuid4(), uuid4(), data)
    two = await repo.propose(scope(), uuid4(), uuid4(), data)
    applied = await repo.confirm(scope(), one.proposal_id, one.digest)
    assert applied.result is not None and applied.result.version == 2
    stale = await repo.confirm(scope(), two.proposal_id, two.digest)
    assert stale.status == "stale" and stale.result is None


async def test_stale_legacy_transition_does_not_commit_partial_draft_materialization(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    first = await repo.propose(scope(), uuid4(), uuid4(), create_input())
    created = await repo.confirm(scope(), first.proposal_id, first.digest)
    assert created.result is not None
    async with factory.begin() as session:
        await session.execute(delete(ProductDraftRow))
        await session.execute(update(ProductRow).values(is_active=True, published_revision=None))
    proposed = await repo.propose(
        scope(),
        uuid4(),
        uuid4(),
        CatalogProposalInput(
            operation="publish", product_id=created.result.product_id, expected_version=1
        ),
    )
    assert (await repo.confirm(scope(), proposed.proposal_id, proposed.digest)).status == "stale"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ProductDraftRow)) == 0
        product = await session.get(ProductRow, (scope().tenant_id, created.result.product_id))
        assert product is not None and product.published_revision is None


async def test_publish_proposal_binds_customer_price_separately_from_working_draft(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    first = await repo.propose(scope(), uuid4(), uuid4(), create_input())
    created = await repo.confirm(scope(), first.proposal_id, first.digest)
    assert created.result is not None
    product_id = created.result.product_id
    publish = await repo.propose(
        scope(),
        uuid4(),
        uuid4(),
        CatalogProposalInput(operation="publish", product_id=product_id, expected_version=1),
    )
    await repo.confirm(scope(), publish.proposal_id, publish.digest)
    content = create_input().content
    assert content is not None
    edit = await repo.propose(
        scope(),
        uuid4(),
        uuid4(),
        CatalogProposalInput(
            operation="update",
            product_id=product_id,
            expected_version=2,
            content=content.model_copy(update={"price_minor": 45600}),
        ),
    )
    await repo.confirm(scope(), edit.proposal_id, edit.digest)
    next_publish = await repo.propose(
        scope(),
        uuid4(),
        uuid4(),
        CatalogProposalInput(operation="publish", product_id=product_id, expected_version=3),
    )
    assert next_publish.before is not None and next_publish.before.price_minor == 45600
    assert (
        next_publish.published_before is not None
        and next_publish.published_before.price_minor == 12300
    )
    assert (await repo.get(scope(), next_publish.proposal_id)) == next_publish
    async with factory.begin() as session:
        row = await session.get(CatalogProposalRow, (scope().tenant_id, next_publish.proposal_id))
        assert row is not None and row.published_snapshot is not None
        historical = dict(row.published_snapshot)
        historical.pop("category", None)
        row.published_snapshot = historical
    historical_proposal = await repo.get(scope(), next_publish.proposal_id)
    assert historical_proposal.published_before is not None
    assert historical_proposal.published_before.category == "other"


async def test_legacy_update_proposal_preserves_draft_category_and_snapshots_load(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    base_input = create_input()
    assert base_input.content is not None
    creation = base_input.model_copy(update={
        "content": base_input.content.model_copy(update={"category": "home"})
    })
    proposed = await repo.propose(scope(), uuid4(), uuid4(), creation)
    created = await repo.confirm(scope(), proposed.proposal_id, proposed.digest)
    assert created.result is not None and created.result.category == "home"
    product_id = created.result.product_id
    legacy_content = create_input().content
    assert legacy_content is not None
    legacy_input = CatalogProposalInput(
        operation="update", product_id=product_id, expected_version=1,
        content=legacy_content,
    )
    update_request = uuid4()
    edit = await repo.propose(scope(), update_request, uuid4(), legacy_input)
    async with factory.begin() as session:
        row = await session.get(CatalogProposalRow, (scope().tenant_id, edit.proposal_id))
        assert row is not None
        input_snapshot = deepcopy(row.input_snapshot)
        snapshot_content = input_snapshot.get("content")
        assert isinstance(snapshot_content, dict)
        snapshot_content.pop("category", None)
        assert row.before_snapshot is not None
        before_snapshot = dict(row.before_snapshot)
        before_snapshot.pop("category", None)
        row.input_snapshot = input_snapshot
        row.before_snapshot = before_snapshot
    restored = await repo.get(scope(), edit.proposal_id)
    assert restored.before is not None and restored.before.category == "other"
    assert restored.input.content is not None and restored.input.content.category is None
    replay = await repo.propose(scope(), update_request, uuid4(), legacy_input)
    assert replay.proposal_id == edit.proposal_id
    applied = await repo.confirm(scope(), edit.proposal_id, edit.digest)
    assert applied.result is not None and applied.result.category == "home"
    async with factory() as session:
        draft = await session.get(ProductDraftRow, (scope().tenant_id, product_id))
        assert draft is not None and draft.category == "home"
