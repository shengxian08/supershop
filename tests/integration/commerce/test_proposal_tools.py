from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.proposals import CatalogProposalService
from ecommerce_agent.infrastructure.database.catalog_proposals import (
    PostgresCatalogProposalRepository,
)
from ecommerce_agent.infrastructure.database.models import CatalogProposalRow, ProductRow
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import (
    SqlAlchemyCatalogManagementRepository,
)
from ecommerce_agent.tools.adapters.list_managed_products import ListManagedProductsTool
from ecommerce_agent.tools.adapters.propose_catalog_change import ProposeCatalogChangeTool
from ecommerce_agent.tools.contracts import ToolContext, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
from tests.integration.commerce.test_proposals import create_input, scope
from tests.integration.modules.catalog.test_catalog_management import EDITOR, MANAGER, factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_model_tool_can_only_propose_and_cannot_inject_confirmation(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = ProposeCatalogChangeTool(
        CatalogProposalService(PostgresCatalogProposalRepository(factory))
    )
    context = ToolContext(MANAGER, trace_id=uuid4(), run_id=uuid4())
    input = create_input().model_dump(mode="json")
    result = await tool.invoke(context=context, arguments=to_json_object(input))
    assert result.status == "pending"
    assert await tool.invoke(context=context, arguments=to_json_object(input)) == result
    injections: list[dict[str, object]] = [
        {"confirmed": True},
        {"actor_subject": "admin"},
        {"operation": "execute_sql"},
    ]
    for injected in injections:
        with pytest.raises(ToolArgumentValidationError):
            await tool.invoke(context=context, arguments=to_json_object({**input, **injected}))
    with pytest.raises(ToolRejectedError):
        await tool.invoke(context=ToolContext(MANAGER), arguments=to_json_object(input))
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ProductRow)) == 0
        assert await session.scalar(select(func.count()).select_from(CatalogProposalRow)) == 1


async def test_model_can_discover_unpublished_drafts_before_proposing_changes(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repository = PostgresCatalogProposalRepository(factory)
    proposal = await repository.propose(scope(), uuid4(), uuid4(), create_input())
    applied = await repository.confirm(scope(), proposal.proposal_id, proposal.digest)
    assert applied.result is not None
    tool = ListManagedProductsTool(
        CatalogManagementService(SqlAlchemyCatalogManagementRepository(factory))
    )
    result = await tool.invoke(
        context=ToolContext(EDITOR), arguments=to_json_object({"cursor": None})
    )
    assert len(result.items) == 1 and result.items[0].product_id == applied.result.product_id
    assert result.items[0].status == "draft" and result.items[0].version == 1
    assert not result.has_more and result.next_cursor is None


async def test_model_supplied_sku_is_ignored_for_price_update_proposal(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repository = PostgresCatalogProposalRepository(factory)
    created = await repository.propose(scope(), uuid4(), uuid4(), create_input())
    applied = await repository.confirm(scope(), created.proposal_id, created.digest)
    assert applied.result is not None
    service = CatalogProposalService(repository)
    tool = ProposeCatalogChangeTool(service)
    original = create_input()
    assert original.content is not None
    result = await tool.invoke(
        context=ToolContext(MANAGER, trace_id=uuid4(), run_id=uuid4()),
        arguments=to_json_object({
            "operation": "update",
            "product_id": str(applied.result.product_id),
            "expected_version": applied.result.version,
            "sku": applied.result.sku,
            "content": {**original.content.model_dump(mode="json"), "price_minor": 19_900},
        }),
    )

    proposal = await service.get(actor=MANAGER, proposal_id=result.proposal_id)
    assert proposal.status == "pending"
    assert proposal.input.sku is None
    assert proposal.input.content is not None
    assert proposal.input.content.price_minor == 19_900
    assert proposal.before is not None and proposal.before.price_minor == 12_300
    confirmed = await service.confirm(
        actor=MANAGER, proposal_id=proposal.proposal_id, digest=proposal.digest
    )
    assert confirmed.result is not None
    assert confirmed.result.price_minor == 19_900
    assert confirmed.result.sku == applied.result.sku
