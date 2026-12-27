import asyncio
from datetime import datetime, time, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.commerce.reconciliation_reviews import ReviewDetail, ReviewError, SubmitReview
from ecommerce_agent.commerce.reconciliations import SHANGHAI, SubmitReconciliation
from ecommerce_agent.commerce.trade_bills import BillEntry, TradeBill
from ecommerce_agent.infrastructure.database.reconciliation_reviews import (
    PostgresReconciliationReviewRepository,
)
from tests.integration.commerce.test_reconciliations import repository
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
)

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def prepared(
    factory: async_sessionmaker[AsyncSession], count: int = 2, days_ago: int = 0
) -> UUID:
    repo = repository(factory)
    day = (await repo.config(scope(MANAGER))).max_bill_date - timedelta(days=days_ago)
    result = await repo.submit(
        scope(MANAGER),
        SubmitReconciliation(client_request_id=uuid4(), bill_date=day, reason="daily"),
        uuid4(),
    )
    work = await repo.claim()
    assert work is not None
    instant = datetime.combine(day, time(12), SHANGHAI)
    entries = tuple(
        BillEntry(
            "payment",
            uuid4().hex,
            str(i),
            None,
            None,
            instant,
            200,
            1,
            "CNY",
            None,
            "NATIVE",
            "app",
        )
        for i in range(count)
    )
    await repo.complete(work, TradeBill(day, entries, "a" * 64, "b" * 40))
    return result.report.reconciliation_id


async def test_review_event_and_current_state_replay_are_distinct_and_atomic(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    report = await prepared(factory)
    repo = PostgresReconciliationReviewRepository(factory)
    who = scope(MANAGER)
    original = await repo.detail(who, report, 1)
    assert original.item.review.state == "unreviewed" and original.item.review.version == 0
    begin = SubmitReview(
        client_request_id=uuid4(), expected_version=0, action="begin", note="核实原单"
    )
    started = await repo.act(who, report, 1, begin, uuid4())
    assert started.event.version == 1 and not started.replayed
    recorded = await repo.act(
        who,
        report,
        1,
        SubmitReview(
            client_request_id=uuid4(),
            expected_version=1,
            action="record",
            note="已核对原系统并记录结论",
        ),
        uuid4(),
    )
    assert recorded.current.item.review.state == "recorded"
    replay = await PostgresReconciliationReviewRepository(factory).recover(
        who, begin.client_request_id
    )
    assert replay.replayed and replay.event == started.event
    assert replay.current.item.review.version == 2 and len(replay.current.events) == 2
    assert replay.current.item.entry == original.item.entry
    assert (await repo.act(who, report, 1, begin, uuid4())).event == started.event
    assert (await repo.queue(who)).items[0].entry.ordinal != 1
    assert (await repo.queue(who, "recorded")).items[0].entry.ordinal == 1
    reopened = await repo.act(
        who,
        report,
        1,
        SubmitReview(
            client_request_id=uuid4(),
            expected_version=2,
            action="reopen",
            note="出现新证据需要重新核对",
        ),
        uuid4(),
    )
    assert reopened.current.item.review.state == "in_progress"


async def test_request_identity_and_target_conflicts_cannot_cross_scope(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    report = await prepared(factory)
    repo = PostgresReconciliationReviewRepository(factory)
    body = SubmitReview(client_request_id=uuid4(), expected_version=0, action="begin", note="核查")
    await repo.act(scope(MANAGER), report, 1, body, uuid4())
    with pytest.raises(ReviewError) as conflict:
        await repo.act(scope(MANAGER), report, 2, body, uuid4())
    assert conflict.value.code == "BILL_REVIEW_CONFLICT"
    for actor in (EDITOR, FOREIGN):
        with pytest.raises(PurchaseError):
            await repo.detail(scope(actor), report, 1)
        with pytest.raises(PurchaseError):
            await repo.recover(scope(actor), body.client_request_id)


async def test_recovery_refreshes_case_under_lock_before_reading_newer_events(
    factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = await prepared(factory)
    writer = PostgresReconciliationReviewRepository(factory)
    reader = PostgresReconciliationReviewRepository(factory)
    body = SubmitReview(
        client_request_id=uuid4(), expected_version=0, action="begin", note="开始核对"
    )
    await writer.act(scope(MANAGER), report, 1, body, uuid4())
    selected, proceed = asyncio.Event(), asyncio.Event()
    original = reader._detail

    async def paused(
        session: AsyncSession, who: PurchaseScope, report_id: UUID, ordinal: int
    ) -> ReviewDetail:
        selected.set()
        await proceed.wait()
        return await original(session, who, report_id, ordinal)

    monkeypatch.setattr(reader, "_detail", paused)
    recovery = asyncio.create_task(reader.recover(scope(MANAGER), body.client_request_id))
    try:
        async with asyncio.timeout(5):
            await selected.wait()
        await writer.act(
            scope(MANAGER),
            report,
            1,
            SubmitReview(
                client_request_id=uuid4(), expected_version=1, action="record", note="已经核实"
            ),
            uuid4(),
        )
    finally:
        proceed.set()
    recovered = await recovery
    assert recovered.current.events[0].version == 2
    assert recovered.current.item.review.version == 2
    assert recovered.current.item.review.state == "recorded"
