from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.commerce.reconciliation_reviews import SubmitReview
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.merchant_overview import PostgresMerchantOverview
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.reconciliation_models import (
    ReconciliationEntryRow,
    ReconciliationRow,
)
from ecommerce_agent.infrastructure.database.reconciliation_reviews import (
    PostgresReconciliationReviewRepository,
)
from tests.integration.commerce.test_aftersales import approved, requested
from tests.integration.commerce.test_payment_reviews import review_payment
from tests.integration.commerce.test_reconciliation_reviews import prepared
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_empty_and_payment_state_changes(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo = PostgresMerchantOverview(factory)
    empty = await repo.read(scope(MANAGER))
    assert empty.version == 1 and empty.snapshot_at.tzinfo is not None
    assert all(bucket.count == 0 and not bucket.capped for bucket in empty.buckets)
    payment = await review_payment(factory, service)
    result = await repo.read(scope(MANAGER))
    assert result.buckets[0].kind == "payment_review" and result.buckets[0].count == 1
    assert all(b.count == 0 for b in (await repo.read(scope(FOREIGN))).buckets)
    assert str(payment) not in result.model_dump_json()
    async with factory.begin() as session:
        await session.execute(
            update(PaymentRow).where(PaymentRow.id == payment).values(state="open")
        )
    assert (await repo.read(scope(MANAGER))).buckets[0].count == 0


async def test_manual_after_sale_and_return_counts(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, _, case = await requested(factory, service)
    repo = PostgresMerchantOverview(factory)
    assert [b.count for b in (await repo.read(scope(MANAGER))).buckets] == [0, 1, 0, 0, 0]
    async with factory.begin() as session:
        await session.execute(
            update(AfterSaleRow)
            .where(AfterSaleRow.id == case.case_id)
            .values(status="return_in_transit")
        )
    view = await repo.read(scope(MANAGER))
    assert [b.count for b in view.buckets] == [0, 0, 1, 0, 0]
    assert "private reason" not in view.model_dump_json()


async def test_refund_only_counts_review(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    await approved(factory, service)
    repo = PostgresMerchantOverview(factory)
    assert (await repo.read(scope(MANAGER))).buckets[3].count == 0
    async with factory.begin() as session:
        await session.execute(update(RefundRow).values(state="review"))
    assert (await repo.read(scope(MANAGER))).buckets[3].count == 1


async def test_bill_counter_cap_and_recorded_exclusion(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    report = await prepared(factory, count=1001)
    repo = PostgresMerchantOverview(factory)
    before = (await repo.read(scope(MANAGER))).buckets[4]
    assert before.count == 1000 and before.capped
    reviews = PostgresReconciliationReviewRepository(factory)
    for version, action in [(0, "begin"), (1, "record")]:
        await reviews.act(
            scope(MANAGER),
            report,
            1,
            SubmitReview.model_validate(
                dict(
                    client_request_id=uuid4(),
                    expected_version=version,
                    action=action,
                    note="人工核查",
                )
            ),
            uuid4(),
        )
    after = (await repo.read(scope(MANAGER))).buckets[4]
    assert after.count == 1000 and not after.capped
    assert (await repo.read(scope(FOREIGN))).buckets[4].count == 0
    async with factory.begin() as session:
        await session.execute(
            update(ReconciliationEntryRow)
            .where(
                ReconciliationEntryRow.reconciliation_id == report,
                ReconciliationEntryRow.ordinal == 2,
            )
            .values(issue="matched")
        )
    assert (await repo.read(scope(MANAGER))).buckets[4].count == 999
    async with factory.begin() as session:
        await session.execute(
            update(ReconciliationRow)
            .where(ReconciliationRow.id == report)
            .values(
                state="failed",
                snapshot_at=None,
                summary=None,
            )
        )
    assert (await repo.read(scope(MANAGER))).buckets[4].count == 0


@pytest.mark.parametrize("guard", ["editor", "subject", "customer", "revoked"])
async def test_current_full_identity_required(
    factory: async_sessionmaker[AsyncSession], guard: str
) -> None:
    who = scope(EDITOR) if guard == "editor" else scope(MANAGER)
    if guard == "subject":
        who = replace(who, subject="other")
    if guard == "customer":
        who = replace(who, customer_id=uuid4())
    if guard == "revoked":
        async with factory.begin() as session:
            await session.execute(update(CatalogMembershipRow).values(is_active=False))
    with pytest.raises(PurchaseError) as error:
        await PostgresMerchantOverview(factory).read(who)
    assert error.value.code == "PURCHASE_FORBIDDEN"
