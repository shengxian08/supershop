import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.commerce.reconciliation_reviews import (
    ReviewAction,
    ReviewError,
    ReviewReceipt,
    SubmitReview,
)
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from ecommerce_agent.infrastructure.database.reconciliation_models import ReconciliationRow
from ecommerce_agent.infrastructure.database.reconciliation_review_models import (
    ReconciliationReviewCaseRow as Case,
)
from ecommerce_agent.infrastructure.database.reconciliation_review_models import (
    ReconciliationReviewEventRow as Event,
)
from ecommerce_agent.infrastructure.database.reconciliation_reviews import (
    PostgresReconciliationReviewRepository,
)
from ecommerce_agent.security.actor import ActorContext
from tests.integration.commerce.test_reconciliation_reviews import prepared
from tests.integration.modules.catalog.test_catalog_management import EDITOR, MANAGER, factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_concurrent_commands_and_replays_create_one_event_per_version(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    report = await prepared(factory)
    repo = PostgresReconciliationReviewRepository(factory)
    who = scope(MANAGER)
    bodies = [
        SubmitReview(client_request_id=uuid4(), expected_version=0, action="begin", note="开始核对")
        for _ in range(6)
    ]
    results = await asyncio.gather(
        *(repo.act(who, report, 1, body, uuid4()) for body in bodies),
        return_exceptions=True,
    )
    assert sum(isinstance(r, ReviewReceipt) for r in results) == 1
    assert (
        sum(isinstance(r, ReviewError) and r.code == "BILL_REVIEW_CONFLICT" for r in results) == 5
    )
    body = SubmitReview(
        client_request_id=uuid4(), expected_version=1, action="record", note="核对完毕"
    )
    receipts = await asyncio.gather(*(repo.act(who, report, 1, body, uuid4()) for _ in range(6)))
    assert sum(not receipt.replayed for receipt in receipts) == 1
    assert all(receipt.event == receipts[0].event for receipt in receipts)
    assert len((await repo.detail(who, report, 1)).events) == 2


async def test_event_failure_rolls_back_case_and_request_can_be_retried(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    report = await prepared(factory)
    repo = PostgresReconciliationReviewRepository(factory)
    body = SubmitReview(
        client_request_id=uuid4(), expected_version=0, action="begin", note="原请求"
    )

    def fail_event(session: Session, *_: object) -> None:
        if any(isinstance(row, Event) for row in session.new):
            raise SQLAlchemyError("synthetic failure after case flush")

    event.listen(Session, "before_flush", fail_event)
    try:
        with pytest.raises(ReviewError, match="Review operation") as error:
            await repo.act(scope(MANAGER), report, 1, body, uuid4())
        assert error.value.code == "BILL_REVIEW_STORAGE_UNAVAILABLE"
    finally:
        event.remove(Session, "before_flush", fail_event)
    assert (await repo.detail(scope(MANAGER), report, 1)).item.review.version == 0
    with pytest.raises(PurchaseError) as missing:
        await repo.recover(scope(MANAGER), body.client_request_id)
    assert missing.value.code == "PURCHASE_NOT_FOUND"
    assert not (await repo.act(scope(MANAGER), report, 1, body, uuid4())).replayed


async def test_queue_history_capacity_and_report_cleanup(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    report = await prepared(factory, 23)
    repo = PostgresReconciliationReviewRepository(factory)
    who = scope(MANAGER)
    first = await repo.queue(who)
    assert [item.entry.ordinal for item in first.items] == list(range(1, 21))
    assert first.has_more and first.next_cursor == f"{report}:20"
    last = await repo.queue(who, cursor=first.next_cursor)
    assert [item.entry.ordinal for item in last.items] == [21, 22, 23]
    assert not last.has_more and last.next_cursor is None
    original = SubmitReview(
        client_request_id=uuid4(), expected_version=0, action="begin", note="开始"
    )
    await repo.act(who, report, 1, original, uuid4())
    for version in range(1, 100):
        await repo.act(
            who,
            report,
            1,
            SubmitReview(
                client_request_id=uuid4(),
                expected_version=version,
                action="note",
                note=f"核对记录 {version}",
            ),
            uuid4(),
        )
    detail = await repo.detail(who, report, 1)
    versions = [item.version for item in detail.events]
    cursor = detail.next_cursor
    while cursor is not None:
        page = await repo.events(who, report, 1, cursor)
        versions.extend(item.version for item in page.items)
        cursor = page.next_cursor
    assert versions == list(range(100, 0, -1))
    with pytest.raises(ReviewError) as full:
        await repo.act(
            who,
            report,
            1,
            SubmitReview(
                client_request_id=uuid4(), expected_version=100, action="note", note="超出上限"
            ),
            uuid4(),
        )
    assert full.value.code == "BILL_REVIEW_CAPACITY"
    replay = await repo.act(who, report, 1, original, uuid4())
    assert replay.event.version == 1 and replay.current.item.review.version == 100
    async with factory.begin() as session:
        await session.execute(delete(ReconciliationRow).where(ReconciliationRow.id == report))
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(Case)) == 0
        assert await session.scalar(select(func.count()).select_from(Event)) == 0


async def test_current_role_and_full_identity_are_required_even_for_replay(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    report = await prepared(factory)
    repo = PostgresReconciliationReviewRepository(factory)
    body = SubmitReview(
        client_request_id=uuid4(), expected_version=0, action="begin", note="原身份"
    )
    await repo.act(scope(MANAGER), report, 1, body, uuid4())
    other_subject = ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "other-manager")
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == EDITOR.tenant_id,
                CatalogMembershipRow.customer_id == EDITOR.customer_id,
            )
            .values(role="catalog_manager")
        )
        session.add(
            CatalogMembershipRow(
                tenant_id=other_subject.tenant_id,
                customer_id=other_subject.customer_id,
                actor_subject=other_subject.subject,
                role="catalog_manager",
                is_active=True,
            )
        )
    for actor in (EDITOR, other_subject):
        assert (await repo.detail(scope(actor), report, 1)).item.review.version == 1
        with pytest.raises(PurchaseError) as missing:
            await repo.recover(scope(actor), body.client_request_id)
        assert missing.value.code == "PURCHASE_NOT_FOUND"
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
                CatalogMembershipRow.actor_subject == MANAGER.subject,
            )
            .values(is_active=False)
        )
    with pytest.raises(PurchaseError):
        await repo.act(scope(MANAGER), report, 1, body, uuid4())
    with pytest.raises(PurchaseError):
        await repo.recover(scope(MANAGER), body.client_request_id)


async def test_cross_report_cursor_continues_after_review_state_changes(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    older = await prepared(factory, 2)
    newer = await prepared(factory, 23, days_ago=1)
    repo = PostgresReconciliationReviewRepository(factory)
    who = scope(MANAGER)
    first = await repo.queue(who)
    assert all(item.reconciliation_id == newer for item in first.items)
    assert first.next_cursor == f"{newer}:20"
    actions: tuple[ReviewAction, ...] = ("begin", "record")
    for version, action in enumerate(actions):
        await repo.act(
            who,
            newer,
            20,
            SubmitReview(
                client_request_id=uuid4(),
                expected_version=version,
                action=action,
                note="处理游标所在记录",
            ),
            uuid4(),
        )
    remaining = await repo.queue(who, cursor=first.next_cursor)
    assert [(item.reconciliation_id, item.entry.ordinal) for item in remaining.items] == [
        (newer, 21),
        (newer, 22),
        (newer, 23),
        (older, 1),
        (older, 2),
    ]
    assert not remaining.has_more
    assert len((await repo.queue(who, "recorded")).items) == 1
    for malformed in (f"{newer}:020", f"{newer}:0", f"{newer}:40001", "x" * 44):
        with pytest.raises(ReviewError):
            await repo.queue(who, cursor=malformed)
    with pytest.raises(PurchaseError) as missing:
        await repo.queue(who, cursor=f"{uuid4()}:1")
    assert missing.value.code == "PURCHASE_NOT_FOUND"
