# ruff: noqa: RUF001
import asyncio
from collections.abc import AsyncIterator
from uuid import UUID, uuid4, uuid5

import pytest
import pytest_asyncio
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.agent.models.interaction import UiContext, UiEntity, WorkflowPlan, WorkflowStep
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseOrder
from ecommerce_agent.infrastructure.database.models import AgentRunRow, AgentSessionRow, ProductRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    PurchaseReceiptRow,
)
from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.portfolio.buy_now import PostgresPortfolioBuyNow
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID
from ecommerce_agent.portfolio.seed import seed_portfolio_demo
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    FailureCategory,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
)
from tests.integration.portfolio.test_buy_now import (
    _owner,
    _start_run,
    service,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
type Factory = async_sessionmaker[AsyncSession]


@pytest.fixture(scope="module")
def effect_database_url(
    migrated_postgres_url: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> str:
    async def seed() -> None:
        engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
        directory = tmp_path_factory.mktemp("purchase-effect-baseline")
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await seed_portfolio_demo(
                factory,
                image_service=service(factory, directory),
                blob_store=FileBlobStore(directory),
            )
        finally:
            await engine.dispose()

    asyncio.run(seed())
    return migrated_postgres_url


@pytest_asyncio.fixture
async def purchase_context(
    effect_database_url: str,
) -> AsyncIterator[tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore]]:
    engine = build_async_engine(DatabaseOptions(url=effect_database_url))
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                factory = async_sessionmaker(
                    connection,
                    expire_on_commit=False,
                    join_transaction_mode="create_savepoint",
                )
                yield (
                    factory,
                    PostgresPortfolioBuyNow(factory),
                    PostgresSessionStore(
                        factory,
                        run_timeout_seconds=300,
                    ),
                )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def unfinished_root(
    factory: Factory,
    buyer: PostgresPortfolioBuyNow,
    store: PostgresSessionStore,
    *,
    committed: bool,
) -> tuple[UUID, PurchaseOrder | None]:
    page = UiContext(page="shop", selection=(UiEntity(kind="product", id=PORTFOLIO_PRODUCT_ID),))
    root = await _start_run(factory, "买这个", ui_context=page)
    claim = await store.claim_next()
    assert claim is not None and claim.started.run.run_id == root
    order = (
        await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, root, uuid4())
        if committed
        else None
    )
    # A dropped response can leave the task target at the original product even
    # after checkout committed. Persistent receipts must remain authoritative.
    plan = WorkflowPlan(
        id=root,
        title="购买选中商品",
        status="failed",
        steps=(
            WorkflowStep(
                id="buy",
                kind="cart_change",
                operation="purchase",
                title="购买",
                status="failed",
                target=UiEntity(kind="product", id=PORTFOLIO_PRODUCT_ID),
            ),
        ),
    )
    await store.finish_run(
        _owner(),
        FinishRunCommand(
            root,
            RunStatus.FAILED,
            1,
            1 if committed else 0,
            FailureCategory.MODEL_TIMEOUT,
            claim_token=claim.claim_token,
            workflow=plan,
        ),
    )
    return root, order


async def continue_run(factory: Factory, root: UUID, message: str = "继续") -> UUID:
    return await _start_run(factory, message, ui_context=UiContext(page="agent", workflow_id=root))


async def checkout_count(factory: Factory) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(CheckoutRow)) or 0)


async def test_committed_pending_payment_is_recovered_under_original_operation(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
) -> None:
    factory, buyer, store = purchase_context
    root, original = await unfinished_root(factory, buyer, store, committed=True)
    assert original is not None and original.status == "pending_payment"
    before = await checkout_count(factory)
    current = await continue_run(factory, root, "买这个")
    recovered = await buyer.buy(
        PORTFOLIO_CUSTOMER,
        PORTFOLIO_PRODUCT_ID,
        1,
        current,
        uuid4(),
        operation_run_id=root,
    )
    assert recovered.order_id == original.order_id
    assert await checkout_count(factory) == before
    assert await buyer.recover(PORTFOLIO_CUSTOMER, current) == original.order_id


@pytest.mark.parametrize(
    ("message", "quantity"),
    [
        ("继续", 1),
        ("2件", 2),
        ("继续处理原任务：购买选中商品", 1),
        ("继续处理原任务：购买选中商品。本次选择：当前商品", 1),
        ("继续处理原任务：购买选中商品。本次选择：买这个5件", 1),
        ("继续处理原任务：购买选中商品。本次选择：不要购买，取消任务，数量改成5件", 1),
        ("数量改成2件", 2),
    ],
)
async def test_terminal_root_without_receipt_can_complete_once_using_current_run_fence(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
    message: str,
    quantity: int,
) -> None:
    factory, buyer, store = purchase_context
    root, _ = await unfinished_root(factory, buyer, store, committed=False)
    before = await checkout_count(factory)
    current = await continue_run(factory, root, message)
    first = await buyer.buy(
        PORTFOLIO_CUSTOMER,
        PORTFOLIO_PRODUCT_ID,
        quantity,
        current,
        uuid4(),
        operation_run_id=root,
    )
    replay = await buyer.buy(
        PORTFOLIO_CUSTOMER,
        PORTFOLIO_PRODUCT_ID,
        quantity,
        current,
        uuid4(),
        operation_run_id=root,
    )
    assert first.order_id == replay.order_id
    assert first.items[0].quantity == quantity
    assert await checkout_count(factory) == before + 1
    async with factory() as session:
        receipt = await session.get(
            PurchaseReceiptRow,
            (
                PORTFOLIO_CUSTOMER.tenant_id,
                PORTFOLIO_CUSTOMER.customer_id,
                PORTFOLIO_CUSTOMER.subject,
                root,
            ),
        )
        assert receipt is not None and receipt.kind == "checkout"
        payment = await session.scalar(
            select(PaymentRow).where(
                PaymentRow.order_id == first.order_id,
            )
        )
        assert payment is not None
        assert payment.request_id == uuid5(root, "portfolio-synthetic-payment")


async def test_cancelled_current_run_cannot_create_an_original_operation_effect(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
) -> None:
    factory, buyer, store = purchase_context
    root, _ = await unfinished_root(factory, buyer, store, committed=False)
    current = await continue_run(factory, root)
    async with factory() as session:
        request = await session.scalar(
            select(AgentRunRow.client_request_id).where(
                AgentRunRow.id == current,
            )
        )
    assert request is not None
    await store.cancel_request(_owner(), request)
    before = await checkout_count(factory)
    with pytest.raises(PurchaseError) as denied:
        await buyer.buy(
            PORTFOLIO_CUSTOMER,
            PORTFOLIO_PRODUCT_ID,
            1,
            current,
            uuid4(),
            operation_run_id=root,
        )
    assert denied.value.code == "PURCHASE_FORBIDDEN"
    assert await checkout_count(factory) == before


async def test_operation_root_requires_full_owner_even_if_context_points_to_it(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
) -> None:
    factory, buyer, store = purchase_context
    foreign = SessionOwner(_owner().tenant_id, _owner().customer_id, "different-subject")
    foreign_root = uuid4()
    await store.begin_run(
        BeginRunCommand(
            foreign,
            foreign_root,
            uuid4(),
            uuid4(),
            None,
            "a" * 64,
            durable_message="买QL-ANC-01",
        )
    )
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == foreign_root)
            .values(
                workflow_plan=WorkflowPlan(
                    id=foreign_root,
                    title="购买",
                    steps=(
                        WorkflowStep(
                            id="buy",
                            kind="cart_change",
                            operation="purchase",
                            title="购买",
                        ),
                    ),
                ).model_dump(mode="json"),
            )
        )
    current = await _start_run(factory)
    # Simulate a caller bypassing the API/store's first authorization boundary.
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == current)
            .values(
                ui_context=UiContext(page="agent", workflow_id=foreign_root).model_dump(
                    mode="json"
                ),
            )
        )
    before = await checkout_count(factory)
    with pytest.raises(PurchaseError) as denied:
        await buyer.buy(
            PORTFOLIO_CUSTOMER,
            PORTFOLIO_PRODUCT_ID,
            1,
            current,
            uuid4(),
            operation_run_id=foreign_root,
        )
    assert denied.value.code == "PURCHASE_FORBIDDEN"
    assert await checkout_count(factory) == before


@pytest.mark.parametrize("message", ["不要购买,取消", "看看其它商品", "改为2件"])
async def test_current_non_purchase_language_cannot_reuse_old_goal_as_authority(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
    message: str,
) -> None:
    factory, buyer, store = purchase_context
    root, _ = await unfinished_root(factory, buyer, store, committed=False)
    current = await continue_run(factory, root, message)
    before = await checkout_count(factory)
    with pytest.raises(PurchaseError):
        await buyer.buy(
            PORTFOLIO_CUSTOMER,
            PORTFOLIO_PRODUCT_ID,
            1,
            current,
            uuid4(),
            operation_run_id=root,
        )
    assert await checkout_count(factory) == before


async def test_current_id_cannot_bypass_the_linked_original_effect_namespace(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
) -> None:
    factory, buyer, store = purchase_context
    root, _ = await unfinished_root(factory, buyer, store, committed=True)
    current = await continue_run(factory, root, "买QL-ANC-01")
    before = await checkout_count(factory)
    with pytest.raises(PurchaseError) as denied:
        await buyer.buy(
            PORTFOLIO_CUSTOMER,
            PORTFOLIO_PRODUCT_ID,
            1,
            current,
            uuid4(),
            operation_run_id=current,
        )
    assert denied.value.code == "PURCHASE_FORBIDDEN"
    assert await checkout_count(factory) == before


async def test_owned_operation_without_a_current_workflow_link_is_rejected(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
) -> None:
    factory, buyer, store = purchase_context
    root, _ = await unfinished_root(factory, buyer, store, committed=True)
    current = await _start_run(factory)
    before = await checkout_count(factory)
    with pytest.raises(PurchaseError) as denied:
        await buyer.buy(
            PORTFOLIO_CUSTOMER,
            PORTFOLIO_PRODUCT_ID,
            1,
            current,
            uuid4(),
            operation_run_id=root,
        )
    assert denied.value.code == "PURCHASE_FORBIDDEN"
    assert await checkout_count(factory) == before


async def test_resume_pronoun_cannot_switch_to_a_different_topic_in_live_references(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
) -> None:
    factory, buyer, store = purchase_context
    root, _ = await unfinished_root(factory, buyer, store, committed=False)
    current = await continue_run(factory, root, "买这个")
    async with factory.begin() as session:
        run = await session.scalar(select(AgentRunRow).where(AgentRunRow.id == current))
        other = await session.scalar(
            select(ProductRow.id)
            .where(
                ProductRow.tenant_id == PORTFOLIO_CUSTOMER.tenant_id,
                ProductRow.id != PORTFOLIO_PRODUCT_ID,
                ProductRow.is_active.is_(True),
            )
            .limit(1)
        )
        assert run is not None and other is not None
        await session.execute(
            update(AgentSessionRow)
            .where(
                AgentSessionRow.tenant_id == run.tenant_id,
                AgentSessionRow.id == run.session_id,
            )
            .values(
                references=SessionReferences(
                    focused_product_id=other,
                    selected_product_id=other,
                    product_ids=(other,),
                    last_turn_intent="product_detail",
                ).model_dump(mode="json")
            )
        )
    before = await checkout_count(factory)
    with pytest.raises(PurchaseError):
        await buyer.buy(
            PORTFOLIO_CUSTOMER,
            other,
            1,
            current,
            uuid4(),
            operation_run_id=root,
        )
    assert await checkout_count(factory) == before


async def test_current_explicit_product_selection_can_correct_an_uncommitted_goal(
    purchase_context: tuple[Factory, PostgresPortfolioBuyNow, PostgresSessionStore],
) -> None:
    factory, buyer, store = purchase_context
    root, _ = await unfinished_root(factory, buyer, store, committed=False)
    async with factory() as session:
        other = await session.scalar(
            select(ProductRow.id)
            .where(
                ProductRow.tenant_id == PORTFOLIO_CUSTOMER.tenant_id,
                ProductRow.id != PORTFOLIO_PRODUCT_ID,
                ProductRow.is_active.is_(True),
                ProductRow.archived_at.is_(None),
            )
            .limit(1)
        )
    assert other is not None
    page = UiContext(
        page="shop",
        workflow_id=root,
        selection=(UiEntity(kind="product", id=other),),
    )
    current = await _start_run(factory, "买这个", ui_context=page)
    corrected = await buyer.buy(
        PORTFOLIO_CUSTOMER,
        other,
        1,
        current,
        uuid4(),
        operation_run_id=root,
    )
    assert corrected.items[0].product_id == other
