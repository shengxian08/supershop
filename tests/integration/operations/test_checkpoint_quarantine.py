from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.image_jobs import PostgresImageJobRepository
from ecommerce_agent.infrastructure.database.models import ImageAssetRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.recovery_models import RecoveryStateRow
from ecommerce_agent.media.jobs import ImageJobInput
from ecommerce_agent.operations.checkpoints.contracts import (
    CheckpointError,
    CheckpointManifest,
    FileEntry,
)
from ecommerce_agent.operations.checkpoints.database import head_revision, table_counts
from ecommerce_agent.operations.checkpoints.service import release
from tests.integration.commerce.test_aftersales import approved
from tests.integration.commerce.test_image_jobs import scope as image_scope
from tests.integration.commerce.test_payments import PROVIDER, prepared
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def release_fixture(
    factory: async_sessionmaker[AsyncSession],
    root: Path,
    *,
    prove_rollback: bool = False,
) -> dict[str, int]:
    # This fixture exercises release independently; the separate roundtrip uses real pg_restore.
    now, checkpoint_id = datetime.now(UTC), uuid4()
    async with factory.begin() as session:
        connection = await session.connection()
        counts = await table_counts(connection)
        manifest = CheckpointManifest(
            checkpoint_id=checkpoint_id,
            created_at=now,
            schema_revision=head_revision(),
            files=(FileEntry(path="database.dump", size=0, sha256="a" * 64),),
            table_counts=counts,
        )
        await session.execute(
            insert(RecoveryStateRow).values(
                id=1,
                checkpoint_id=checkpoint_id,
                state="validated",
                created_at=now,
                validated_at=now,
                manifest=manifest.model_dump(mode="json"),
                quarantined={},
            )
        )
        url = connection.engine.url.render_as_string(hide_password=False)
    try:
        with pytest.raises(CheckpointError, match="CHECKPOINT_REVIEW_REQUIRED"):
            await release(url, root, uuid4(), "Synthetic recovery review")
        if prove_rollback:
            import ecommerce_agent.operations.checkpoints.service as service_module
            from ecommerce_agent.operations.checkpoints.quarantine import quarantine_pending

            async def failing(connection):  # type: ignore[no-untyped-def]
                await quarantine_pending(connection)
                raise CheckpointError("CHECKPOINT_RELEASE_FAILED")

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(service_module, "quarantine_pending", failing)
                with pytest.raises(CheckpointError, match="CHECKPOINT_RELEASE_FAILED"):
                    await release(url, root, checkpoint_id, "Synthetic recovery review")
            async with factory() as session:
                guard = await session.get(RecoveryStateRow, 1)
                assert guard and guard.state == "validated" and guard.review_note is None
                assert await session.scalar(select(PaymentRow.state)) == "creating"
        result = await release(url, root, checkpoint_id, "Synthetic recovery review")
        assert result.state == "released" and result.review_note == "Synthetic recovery review"
        assert await release(url, root, checkpoint_id, result.review_note) == result
        return result.quarantined
    finally:
        async with factory.begin() as session:
            await session.execute(delete(RecoveryStateRow))


@pytest.mark.parametrize("state", ["creating", "open", "processing"])
async def test_pending_payments_keep_stock_held_and_are_not_claimed(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    tmp_path: Path,
    state: str,
) -> None:
    purchases, payments, order, product = await prepared(factory, service)
    payment = await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    before = await purchases.inventory(scope(MANAGER), product)
    async with factory.begin() as session:
        await session.execute(update(PaymentRow).values(state=state))
    counts = await release_fixture(factory, tmp_path, prove_rollback=state == "creating")
    assert counts["payments"] == 1
    assert await payments.claim(PROVIDER) is None
    assert await purchases.expire() == 0
    assert await purchases.inventory(scope(MANAGER), product) == before
    async with factory() as session:
        row = await session.get(PaymentRow, (MANAGER.tenant_id, payment.payment_id))
        assert row and row.state == "review" and row.code_url is None and row.lease is None


@pytest.mark.parametrize("running", [False, True])
async def test_pending_refunds_require_review_without_restocking_twice(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    tmp_path: Path,
    running: bool,
) -> None:
    repo, order, receipt = await approved(factory, service)
    if running:
        work = await repo.claim(PROVIDER)
        assert work is not None and await repo.mark_submitted(work)
    counts = await release_fixture(factory, tmp_path)
    assert counts["refunds"] == counts["aftersales"] == 1
    assert await repo.claim(PROVIDER) is None
    detail = await repo.get(scope(MANAGER), receipt.case_id)
    assert detail.case.status == "review"
    assert detail.events[0].action == "refund_review"
    async with factory() as session:
        refund = await session.scalar(select(RefundRow))
        case = await session.scalar(select(AfterSaleRow))
        assert refund and refund.state == "review" and refund.lease is None
        assert case and case.restocked and case.order_id == order.order_id


@pytest.mark.parametrize("running", [False, True])
async def test_images_do_not_restart_after_recovery(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    running: bool,
) -> None:
    repo = PostgresImageJobRepository(factory)
    job = await repo.submit(image_scope(), uuid4(), uuid4(), ImageJobInput(prompt="image"), "test")
    if running:
        assert await repo.claim("test") is not None
    counts = await release_fixture(factory, tmp_path)
    assert counts["image_jobs"] == counts["image_assets"] == 1
    assert await repo.claim("test") is None
    assert (await repo.get(image_scope(), job.job_id)).status == "interrupted"
    async with factory() as session:
        asset = await session.scalar(select(ImageAssetRow))
        assert asset and asset.status == "failed" and asset.lease_expires_at is None


async def test_pending_proposals_require_new_confirmation(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    tmp_path: Path,
) -> None:
    from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalInput
    from ecommerce_agent.infrastructure.database.catalog_proposals import (
        PostgresCatalogProposalRepository,
    )
    from ecommerce_agent.infrastructure.database.dispatch_proposals import (
        PostgresDispatchProposalRepository,
    )
    from ecommerce_agent.infrastructure.database.image_proposals import (
        PostgresImageProposalRepository,
    )
    from tests.integration.commerce.test_fulfillment import paid_order
    from tests.integration.commerce.test_proposals import create_input
    from tests.integration.commerce.test_proposals import scope as catalog_scope

    _, order, _ = await paid_order(factory, service)
    catalog = PostgresCatalogProposalRepository(factory)
    image = PostgresImageProposalRepository(factory)
    dispatch = PostgresDispatchProposalRepository(factory)
    a = await catalog.propose(catalog_scope(), uuid4(), uuid4(), create_input())
    b = await image.propose(image_scope(), uuid4(), uuid4(), ImageJobInput(prompt="image"), "test")
    c = await dispatch.propose(
        scope(MANAGER),
        uuid4(),
        uuid4(),
        DispatchProposalInput(
            order_id=order.order_id,
            carrier="test",
            tracking_number="TEST1",
        ),
    )
    counts = await release_fixture(factory, tmp_path)
    assert (
        counts["catalog_proposals"]
        == counts["image_proposals"]
        == counts["dispatch_proposals"]
        == 1
    )
    assert (await catalog.confirm(catalog_scope(), a.proposal_id, a.digest)).status == "rejected"
    assert (
        await image.confirm(image_scope(), b.proposal_id, b.digest, "test")
    ).status == "rejected"
    assert (await dispatch.confirm(scope(MANAGER), c.proposal_id, c.digest)).status == "rejected"


@pytest.mark.parametrize("running", [False, True])
async def test_payment_rechecks_cancelled(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    tmp_path: Path,
    running: bool,
) -> None:
    from ecommerce_agent.commerce.payment_reviews import SubmitPaymentRecheck
    from ecommerce_agent.infrastructure.database.payment_reviews import (
        PostgresPaymentReviewRepository,
    )
    from tests.integration.commerce.test_payment_reviews import review_payment

    payment_id = await review_payment(factory, service)
    repo = PostgresPaymentReviewRepository(factory)
    await repo.submit(
        scope(MANAGER),
        payment_id,
        SubmitPaymentRecheck(
            client_request_id=uuid4(),
            reason="synthetic review",
        ),
        uuid4(),
        PROVIDER,
    )
    if running:
        assert await repo.claim(PROVIDER) is not None
    counts = await release_fixture(factory, tmp_path)
    assert counts["payment_rechecks"] == 1
    assert await repo.claim(PROVIDER) is None
    detail = await repo.get(scope(MANAGER), payment_id, PROVIDER)
    assert detail.rechecks[0].status == "cancelled" and detail.payment.state == "review"


@pytest.mark.parametrize("running", [False, True])
async def test_refund_rechecks_and_notification_inbox_do_not_resume(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    tmp_path: Path,
    running: bool,
) -> None:
    from ecommerce_agent.infrastructure.database.refund_notification_models import (
        RefundNotificationRow,
    )
    from tests.integration.commerce.test_refund_notifications import notice
    from tests.integration.commerce.test_refund_reviews import setup_review

    _, inbox, work, reviews, body = await setup_review(factory, service)
    await reviews.submit(scope(MANAGER), work.command.refund_id, body, uuid4(), PROVIDER)
    await inbox.notify(PROVIDER, notice(work))
    if running:
        assert await reviews.claim(PROVIDER) is not None
    counts = await release_fixture(factory, tmp_path)
    assert counts["refund_rechecks"] == counts["refund_notifications"] == 1
    assert await reviews.claim(PROVIDER) is None
    detail = await reviews.recheck(scope(MANAGER), work.command.refund_id, body.client_request_id)
    assert detail.status == "cancelled"
    async with factory() as session:
        notification = await session.scalar(select(RefundNotificationRow))
        assert notification and notification.state == "failed" and notification.lease is None


@pytest.mark.parametrize("running", [False, True])
async def test_bill_downloads_do_not_resume(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    running: bool,
) -> None:
    from ecommerce_agent.infrastructure.database.reconciliation_models import ReconciliationRow
    from tests.integration.commerce.test_reconciliations import submitted

    repo, _, _ = await submitted(factory)
    if running:
        assert await repo.claim() is not None
    counts = await release_fixture(factory, tmp_path)
    assert counts["reconciliations"] == 1 and await repo.claim() is None
    async with factory() as session:
        row = await session.scalar(select(ReconciliationRow))
        assert row and row.state == "cancelled" and row.snapshot_at is None


async def test_durable_agent_queue_stops_and_keeps_execution_evidence(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from ecommerce_agent.infrastructure.database.execution_steps import PostgresStepStore
    from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
    from tests.integration.sessions.test_execution_steps import event, owner
    from tests.integration.sessions.test_session_store import command

    store = PostgresSessionStore(factory, run_timeout_seconds=300)
    run = (await store.begin_run(replace(command(owner()), durable_message="synthetic prompt"))).run
    steps = PostgresStepStore(factory)
    claim = await store.claim_next()
    assert claim is not None
    await steps.record(owner(), run.run_id, event(), claim.claim_token)
    counts = await release_fixture(factory, tmp_path)
    assert counts["agent_runs"] == 1 and await store.claim_next() is None
    page = await steps.read(owner(), run.run_id)
    assert page.run_status == "interrupted" and page.items[0].status == "interrupted"
    assert page.items[0].display.input[0].value == "my question"


async def test_old_browser_sessions_and_pending_logins_are_invalidated(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    from ecommerce_agent.infrastructure.database.models import (
        BrowserLoginPendingRow,
        BrowserSessionRow,
        IdentitySubjectBindingRow,
    )

    now = datetime.now(UTC)
    identity = dict(
        tenant_id=MANAGER.tenant_id,
        customer_id=MANAGER.customer_id,
        actor_subject=MANAGER.subject,
        issuer="https://issuer.example.test",
    )
    async with factory.begin() as session:
        await session.execute(insert(IdentitySubjectBindingRow).values(**identity, created_at=now))
        await session.execute(
            insert(BrowserSessionRow).values(
                **identity,
                session_hash="a" * 64,
                csrf_hash="b" * 64,
                created_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
        await session.execute(
            insert(BrowserLoginPendingRow).values(
                state_hash="a" * 64,
                binding_hash="b" * 64,
                nonce_hash="c" * 64,
                code_verifier="d" * 43,
                created_at=now,
                expires_at=now + timedelta(minutes=3),
            )
        )
    counts = await release_fixture(factory, tmp_path)
    assert counts["browser_sessions"] == counts["browser_logins"] == 1
    async with factory() as session:
        assert await session.scalar(select(BrowserSessionRow)) is None
        assert await session.scalar(select(BrowserLoginPendingRow)) is None
