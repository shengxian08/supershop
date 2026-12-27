# ruff: noqa: RUF001
import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent import bootstrap
from ecommerce_agent.agent.models.contracts import (
    ModelRequest,
    ModelResponse,
    SystemMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import StaticActorResolver, install_api_dependencies
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.core.settings import Settings
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    AgentSessionRow,
    ConversationTurnRow,
    OrderRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.portfolio.buy_now import PostgresPortfolioBuyNow
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_BUY_ANSWER,
    PORTFOLIO_CUSTOMER,
    PORTFOLIO_DRAFT_PRODUCT_ID,
    PORTFOLIO_PRODUCT_ID,
    PORTFOLIO_TENANT_ID,
)
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.portfolio.providers import SyntheticPaymentProvider
from ecommerce_agent.portfolio.seed import ensure_base_anchors
from ecommerce_agent.presentation.models import Presentation, ProductDetailBlock, ProductDetailData
from ecommerce_agent.sessions.models import BeginRunCommand, SessionOwner, StartedRun
from ecommerce_agent.tools.adapters.portfolio_buy_now import PortfolioBuyNowTool
from tests.api.test_app import AlwaysReadyProbe

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class ObservedPortfolioProvider(PortfolioDemoProvider):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return await super().generate(request)


@pytest_asyncio.fixture
async def guard_factory(
    migrated_postgres_url: str,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory.begin() as session:
            await session.execute(text("TRUNCATE tenants CASCADE"))
        await ensure_base_anchors(factory)
        yield factory
    finally:
        try:
            async with factory.begin() as session:
                await session.execute(
                    text(
                        "UPDATE agent_runs SET status='interrupted', stage='interrupted', "
                        "failure_category='INTERRUPTED', completed_at=statement_timestamp(), "
                        "updated_at=statement_timestamp() WHERE tenant_id=:id AND status='running'"
                    ), {"id": PORTFOLIO_TENANT_ID},
                )
        finally:
            await engine.dispose()


async def start(factory: async_sessionmaker[AsyncSession], message: str | None) -> UUID:
    actor = PORTFOLIO_CUSTOMER
    assert actor.subject is not None
    started = await PostgresSessionStore(factory, run_timeout_seconds=300).begin_run(
        BeginRunCommand(
            SessionOwner(actor.tenant_id, actor.customer_id, actor.subject),
            uuid4(),
            uuid4(),
            uuid4(),
            None,
            "a" * 64,
            durable_message=message,
        )
    )
    assert isinstance(started, StartedRun)
    return started.run.run_id


async def counts(factory: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
    async with factory() as session:
        return (
            int(await session.scalar(select(func.count()).select_from(OrderRow)) or 0),
            int(await session.scalar(select(func.count()).select_from(PaymentRow)) or 0),
        )


async def continue_purchase(
    factory: async_sessionmaker[AsyncSession], previous_id: UUID, message: str,
    references: SessionReferences, presentation: Presentation | None = None,
) -> UUID:
    """Keep the prior durable user message and finish the turn before a new request."""
    async with factory.begin() as session:
        previous = await session.get(AgentRunRow, (PORTFOLIO_TENANT_ID, previous_id))
        assert previous is not None
        previous.status, previous.stage, previous.model_step_count = "succeeded", "succeeded", 1
        previous.completed_at = previous.updated_at = datetime.now(UTC)
        conversation = await session.get(
            AgentSessionRow, (PORTFOLIO_TENANT_ID, previous.session_id)
        )
        assert conversation is not None
        conversation.references = references.model_dump(mode="json")
        session_id = previous.session_id
        if presentation is not None:
            session.add(ConversationTurnRow(
                tenant_id=PORTFOLIO_TENANT_ID, id=uuid4(), session_id=session_id,
                run_id=previous_id, role="assistant", content="已展示详情",
                sequence_no=previous.session_version * 2, created_at=datetime.now(UTC),
                presentation=presentation.model_dump(mode="json"),
            ))
    actor = PORTFOLIO_CUSTOMER
    assert actor.subject is not None
    started = await PostgresSessionStore(factory, run_timeout_seconds=300).begin_run(
        BeginRunCommand(
            SessionOwner(actor.tenant_id, actor.customer_id, actor.subject),
            uuid4(), uuid4(), uuid4(), session_id, "b" * 64, durable_message=message,
            auto_task_mode=True,
        )
    )
    assert isinstance(started, StartedRun)
    return started.run.run_id


def detail_snapshot(product_id: UUID) -> Presentation:
    return Presentation(blocks=(ProductDetailBlock(data=ProductDetailData(
        product_id=product_id, name="商品", sku="KNOWN", description="已查询的详情",
        price_minor=100, currency="CNY",
    )),))


@pytest.mark.parametrize("message", ["帮我购买这件商品", "就是这个买一件"])
async def test_repository_resolves_explicit_purchase_from_durable_product_detail(
    guard_factory: async_sessionmaker[AsyncSession], message: str,
) -> None:
    previous = await start(guard_factory, "查看这件商品的详情")
    run = await continue_purchase(guard_factory, previous, message, SessionReferences(
        product_ids=(PORTFOLIO_PRODUCT_ID,), last_turn_intent="product_detail",
    ))
    order = await PostgresPortfolioBuyNow(guard_factory).buy(
        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4(),
    )
    assert order.items[0].product_id == PORTFOLIO_PRODUCT_ID
    assert await counts(guard_factory) == (2, 2)


async def test_legacy_session_recovers_latest_detail_instead_of_old_selected_candidate(
    guard_factory: async_sessionmaker[AsyncSession],
) -> None:
    previous = await start(guard_factory, "查看最新商品详情")
    run = await continue_purchase(guard_factory, previous, "帮我购买这件商品",
        SessionReferences(
            product_ids=(PORTFOLIO_DRAFT_PRODUCT_ID, PORTFOLIO_PRODUCT_ID),
            candidate_product_ids=(PORTFOLIO_DRAFT_PRODUCT_ID, PORTFOLIO_PRODUCT_ID),
            selected_product_id=PORTFOLIO_DRAFT_PRODUCT_ID, last_turn_intent="product_detail",
        ), detail_snapshot(PORTFOLIO_PRODUCT_ID))
    order = await PostgresPortfolioBuyNow(guard_factory).buy(
        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4(),
    )
    assert order.items[0].product_id == PORTFOLIO_PRODUCT_ID


async def test_repository_continues_unfinished_purchase_with_explicit_quantity_reply(
    guard_factory: async_sessionmaker[AsyncSession],
) -> None:
    previous = await start(guard_factory, "帮我购买这副耳机")
    run = await continue_purchase(guard_factory, previous, "是的，只要一副", SessionReferences())
    buyer = PostgresPortfolioBuyNow(guard_factory)
    first = await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4())
    replay = await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4())
    assert first.order_id == replay.order_id
    assert await counts(guard_factory) == (2, 2)


async def test_quantity_reply_routes_to_purchase_after_shopping_task(
    guard_factory: async_sessionmaker[AsyncSession],
) -> None:
    detail_run = await start(guard_factory, "查看商品详情")
    previous = await continue_purchase(guard_factory, detail_run, "帮我购买这件商品",
        SessionReferences(
            product_ids=(PORTFOLIO_PRODUCT_ID,), focused_product_id=PORTFOLIO_PRODUCT_ID,
        ),
        detail_snapshot(PORTFOLIO_PRODUCT_ID))
    run = await continue_purchase(guard_factory, previous, "一件", SessionReferences(
        product_ids=(PORTFOLIO_PRODUCT_ID,), selected_task="shopping",
        focused_product_id=PORTFOLIO_PRODUCT_ID,
    ))
    async with guard_factory() as session:
        row = await session.get(AgentRunRow, (PORTFOLIO_TENANT_ID, run))
        assert row is not None and row.task_mode is None
    order = await PostgresPortfolioBuyNow(guard_factory).buy(
        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4(),
    )
    assert order.items[0].quantity == 1


async def test_confirmation_uses_pre_purchase_focus_even_if_failed_turn_observed_another_product(
    guard_factory: async_sessionmaker[AsyncSession],
) -> None:
    detail_run = await start(guard_factory, "查看原商品详情")
    purchase_run = await continue_purchase(guard_factory, detail_run, "帮我购买这件商品",
        SessionReferences(
            product_ids=(PORTFOLIO_PRODUCT_ID,), focused_product_id=PORTFOLIO_PRODUCT_ID,
        ),
        detail_snapshot(PORTFOLIO_PRODUCT_ID))
    confirmation = await continue_purchase(guard_factory, purchase_run, "是的，只要一件",
        SessionReferences(product_ids=(PORTFOLIO_DRAFT_PRODUCT_ID,),
                          focused_product_id=PORTFOLIO_DRAFT_PRODUCT_ID),
        detail_snapshot(PORTFOLIO_DRAFT_PRODUCT_ID))
    buyer = PostgresPortfolioBuyNow(guard_factory)
    async with guard_factory.begin() as session:
        wrong = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID))
        assert wrong is not None
        wrong.is_active = True
    before = await counts(guard_factory)
    with pytest.raises(PurchaseError) as mismatch:
        await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_DRAFT_PRODUCT_ID, 1, confirmation, uuid4())
    assert mismatch.value.reason == "product"
    assert await counts(guard_factory) == before
    order = await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, confirmation, uuid4())
    assert order.items[0].product_id == PORTFOLIO_PRODUCT_ID


@pytest.mark.parametrize(
    "case", ["ambiguous", "wrong_product", "completed", "unrelated", "negative"]
)
async def test_context_never_authorizes_ambiguous_unrelated_or_repeated_purchase(
    guard_factory: async_sessionmaker[AsyncSession], case: str,
) -> None:
    buyer = PostgresPortfolioBuyNow(guard_factory)
    previous = await start(guard_factory, "推荐耳机" if case == "unrelated" else "买耳机")
    if case == "completed":
        await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, previous, uuid4())
    refs = SessionReferences(product_ids=(PORTFOLIO_PRODUCT_ID,))
    message = "是的，只要一副"
    if case == "ambiguous":
        refs = SessionReferences(product_ids=(PORTFOLIO_PRODUCT_ID, PORTFOLIO_DRAFT_PRODUCT_ID))
        message = "帮我购买这件商品"
    elif case == "wrong_product":
        refs = SessionReferences(product_ids=(PORTFOLIO_DRAFT_PRODUCT_ID,))
        message = "帮我购买这件商品"
    elif case == "negative":
        message = "不要买这个"
    run = await continue_purchase(guard_factory, previous, message, refs)
    before = await counts(guard_factory)
    with pytest.raises(PurchaseError):
        await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4())
    assert await counts(guard_factory) == before


@pytest.mark.parametrize(
    ("message", "quantity"),
    [
        ("买耳机", 1),
        ("购买ql-anc-01", 1),
        *[(f"买{n}件耳机", n) for n in range(1, 6)],
    ],
)
async def test_repository_binds_unique_name_or_full_sku_and_quantity(
    guard_factory: async_sessionmaker[AsyncSession],
    message: str,
    quantity: int,
) -> None:
    run = await start(guard_factory, message)
    order = await PostgresPortfolioBuyNow(guard_factory).buy(
        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, quantity, run, uuid4()
    )
    assert order.items[0].quantity == quantity
    assert order.items[0].product_id == PORTFOLIO_PRODUCT_ID
    assert await counts(guard_factory) == (2, 2)


@pytest.mark.parametrize(
    ("message", "quantity", "wrong_id"),
    [
        (None, 1, False),
        ("不要买耳机", 1, False),
        ("买耳机如果便宜", 1, False),
        ("买耳机和音箱", 1, False),
        ("买耳机", 2, False),
        ("买2件耳机", 1, False),
        ("买不存在商品", 1, False),
        ("买耳机", 1, True),
        ("买ql-anc", 1, False),
        ("买QL_ANC_01", 1, False),
    ],
)
async def test_repository_denies_without_creating_order_or_payment(
    guard_factory: async_sessionmaker[AsyncSession],
    message: str | None,
    quantity: int,
    wrong_id: bool,
) -> None:
    run = await start(guard_factory, message)
    async with guard_factory.begin() as session:
        draft = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID))
        assert draft is not None
        draft.is_active = True
    before = await counts(guard_factory)
    with pytest.raises(PurchaseError):
        await PostgresPortfolioBuyNow(guard_factory).buy(
            PORTFOLIO_CUSTOMER,
            PORTFOLIO_DRAFT_PRODUCT_ID if wrong_id else PORTFOLIO_PRODUCT_ID,
            quantity,
            run,
            uuid4(),
        )
    assert await counts(guard_factory) == before


@pytest.mark.parametrize(
    ("message", "quantity", "expected_reason"),
    [("不要买耳机", 1, "intent"), ("买2件耳机", 1, "quantity"),
     ("买未收录商品", 1, "product"), ("买耳机", 1, "amount")],
)
async def test_repository_explains_refusal_without_writing_purchase(
    guard_factory: async_sessionmaker[AsyncSession],
    message: str, quantity: int, expected_reason: str,
) -> None:
    run = await start(guard_factory, message)
    if expected_reason == "amount":
        async with guard_factory.begin() as session:
            product = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID))
            assert product is not None
            product.price_minor = 200_001
    before = await counts(guard_factory)
    with pytest.raises(PurchaseError) as refused:
        await PostgresPortfolioBuyNow(guard_factory).buy(
            PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, quantity, run, uuid4(),
        )
    assert refused.value.code == "INVALID_PURCHASE"
    assert getattr(refused.value, "reason", None) == expected_reason
    assert await counts(guard_factory) == before


@pytest.mark.parametrize("duplicate_sku", [False, True])
async def test_repository_rejects_name_or_sku_candidate_union_ambiguity(
    guard_factory: async_sessionmaker[AsyncSession],
    duplicate_sku: bool,
) -> None:
    query = "QL-ANC-01" if duplicate_sku else "耳机"
    async with guard_factory.begin() as session:
        draft = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID))
        assert draft is not None
        draft.is_active, draft.name = True, query + "备用款"
    run = await start(guard_factory, "买" + query)
    with pytest.raises(PurchaseError):
        await PostgresPortfolioBuyNow(guard_factory).buy(
            PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4()
        )
    assert await counts(guard_factory) == (1, 1)


async def test_paid_receipt_replays_after_run_and_catalog_no_longer_allow_new_purchase(
    guard_factory: async_sessionmaker[AsyncSession],
) -> None:
    buyer = PostgresPortfolioBuyNow(guard_factory)
    run = await start(guard_factory, "买耳机")
    order = await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4())
    async with guard_factory.begin() as session:
        run_row = await session.get(AgentRunRow, (PORTFOLIO_TENANT_ID, run))
        order_row = await session.get(OrderRow, (PORTFOLIO_TENANT_ID, order.order_id))
        product = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID))
        assert run_row is not None and order_row is not None and product is not None
        run_row.status, run_row.completed_at, run_row.durable_message = (
            "succeeded",
            datetime.now(UTC),
            None,
        )
        run_row.model_step_count = 1
        run_row.updated_at = run_row.completed_at
        order_row.status, product.is_active = "paid", False
    replay = await buyer.buy(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4())
    assert replay.order_id == order.order_id and replay.status == "paid"
    assert await counts(guard_factory) == (2, 2)


@pytest.mark.parametrize("change", ["rename", "publish_duplicate"])
async def test_purchase_rechecks_after_concurrent_catalog_transaction(
    guard_factory: async_sessionmaker[AsyncSession],
    change: str,
) -> None:
    run = await start(guard_factory, "买耳机")
    task = None
    async with guard_factory() as merchant:
        await merchant.begin()
        product_id = PORTFOLIO_PRODUCT_ID if change == "rename" else PORTFOLIO_DRAFT_PRODUCT_ID
        row = await merchant.get(ProductRow, (PORTFOLIO_TENANT_ID, product_id))
        assert row is not None
        row.name = "已改名音箱" if change == "rename" else "耳机备用款"
        row.is_active = True
        await merchant.flush()  # Hold ROW EXCLUSIVE until the purchase requests SHARE.
        task = asyncio.create_task(
            PostgresPortfolioBuyNow(guard_factory).buy(
                PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4()
            )
        )
        try:
            waiting = False
            async with asyncio.timeout(2):
                while not waiting:
                    async with guard_factory() as observer:
                        waiting = bool(
                            await observer.scalar(
                                text("""
                            SELECT EXISTS(SELECT 1 FROM pg_locks
                            WHERE relation = 'products'::regclass
                            AND mode = 'ShareLock' AND NOT granted)
                        """)
                            )
                        )
                    if task.done():
                        break
                    await asyncio.sleep(0.01)
            assert waiting, "purchase did not acquire the catalog SHARE lock"
            await merchant.commit()
            with pytest.raises(PurchaseError):
                await task
            assert await counts(guard_factory) == (1, 1)
        finally:
            await merchant.rollback()
            if task is not None and not task.done():
                task.cancel()
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("response_mode", [None, "detailed", "concise"])
async def test_http_requires_durable_purchase_and_pays_exactly_once(
    guard_factory: async_sessionmaker[AsyncSession],
    response_mode: str | None,
) -> None:
    engine = guard_factory.kw["bind"]
    settings = Settings()
    buyer = PostgresPortfolioBuyNow(guard_factory)
    store = PostgresSessionStore(guard_factory, run_timeout_seconds=300)
    provider = ObservedPortfolioProvider()
    dependencies = bootstrap._compose_api_dependencies(
        engine=engine,
        model_provider=provider,
        actor_resolver=StaticActorResolver(PORTFOLIO_CUSTOMER),
        runtime_options=bootstrap._runtime_options(settings),
        tool_options=bootstrap._tool_options(settings),
        readiness_probe=AlwaysReadyProbe(),
        store=store,
        extra_tools=(PortfolioBuyNowTool(buyer),),
        terminal_tool_answers={"portfolio_buy_now": PORTFOLIO_BUY_ANSWER},
    )
    app = create_http_app(app_name="portfolio-guard-contract")
    install_api_dependencies(app, dependencies)
    persistent = dependencies.persistent_chat_service
    assert persistent is not None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        sync = await client.post(
            "/agent/chat", json={"message": "买耳机", "client_request_id": str(uuid4())}
        )
        assert sync.status_code == 200, sync.text
        assert await counts(guard_factory) == (1, 1)
        request = str(uuid4())
        payload = {"message": "我想买一件青岚降噪耳机。", "client_request_id": request}
        if response_mode is not None:
            payload["response_mode"] = response_mode
        submitted = await client.post("/agent/requests", json=payload)
        assert submitted.status_code == 202, submitted.text
        original = await client.get(f"/agent/requests/{request}/input")
        assert original.json()["message"] == payload["message"]
        assert original.json().get("response_mode") == response_mode
        assert await persistent.work_once()
        result = await client.get(f"/agent/requests/{request}/result")
        assert result.status_code == 200, result.text
        model_request = provider.requests[-1]
        assert isinstance(model_request.messages[0], SystemMessage)
        latest_user = [m for m in model_request.messages if isinstance(m, UserMessage)][-1]
        assert latest_user.content == payload["message"]
        if response_mode is not None:
            assert ("分步骤" if response_mode == "detailed" else "简明") in (
                model_request.messages[0].content
            )
        assert await counts(guard_factory) == (2, 2)
        replay = await client.post("/agent/requests", json=payload)
        assert replay.status_code == 200
        assert await counts(guard_factory) == (2, 2)
        changed = {
            **payload, "response_mode": "concise" if response_mode != "concise" else "detailed",
        }
        conflict = await client.post("/agent/requests", json=changed)
        assert conflict.status_code == 409, conflict.text
        assert await counts(guard_factory) == (2, 2)
        payments = PaymentService(
            PostgresPaymentRepository(guard_factory), SyntheticPaymentProvider()
        )
        assert await payments.tick()
        async with guard_factory.begin() as session:
            payment = await session.scalar(
                select(PaymentRow).where(PaymentRow.state == "processing")
            )
            assert payment is not None
            payment.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
            order_id = payment.order_id
        assert await payments.tick()
        async with guard_factory() as session:
            order = await session.get(OrderRow, (PORTFOLIO_TENANT_ID, order_id))
            assert order is not None and order.status == "paid"


async def test_literal_name_match_does_not_treat_underscore_as_sql_wildcard(
    guard_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with guard_factory.begin() as session:
        original = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID))
        other = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID))
        assert original is not None and other is not None
        original.name = "Literal_A"
        other.name, other.is_active = "LiteralBA", True
    run = await start(guard_factory, "买literal_A")
    order = await PostgresPortfolioBuyNow(guard_factory).buy(
        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4()
    )
    assert order.items[0].product_id == PORTFOLIO_PRODUCT_ID


async def test_foreign_tenant_matching_name_does_not_create_ambiguity(
    guard_factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import TenantRow

    async with guard_factory.begin() as session:
        foreign = uuid4()
        session.add(TenantRow(id=foreign))
        await session.flush()
        session.add(
            ProductRow(
                tenant_id=foreign,
                id=uuid4(),
                sku="FOREIGN",
                name="耳机",
                description="other tenant",
                price_minor=100,
                currency="CNY",
                is_active=True,
            )
        )
    run = await start(guard_factory, "买耳机")
    order = await PostgresPortfolioBuyNow(guard_factory).buy(
        PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4()
    )
    assert order.items[0].product_id == PORTFOLIO_PRODUCT_ID


async def test_catalog_lock_timeout_does_not_create_order_or_payment(
    guard_factory: async_sessionmaker[AsyncSession],
) -> None:
    run = await start(guard_factory, "买耳机")
    async with guard_factory.begin() as merchant:
        await merchant.execute(text("LOCK TABLE products IN ROW EXCLUSIVE MODE"))
        with pytest.raises(PurchaseError) as error:
            await PostgresPortfolioBuyNow(guard_factory).buy(
                PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4()
            )
        assert error.value.code == "PURCHASE_STORAGE_UNAVAILABLE"
    assert await counts(guard_factory) == (1, 1)


@pytest.mark.parametrize(
    "query",
    [
        "耳机还是音箱",
        "耳机连同音箱",
        "耳机顺便音箱",
        "耳机要是便宜",
        "耳机假设有折扣",
    ],
)
async def test_alternative_choice_cannot_buy_a_product_named_after_the_entire_query(
    guard_factory: async_sessionmaker[AsyncSession],
    query: str,
) -> None:
    async with guard_factory.begin() as session:
        product = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID))
        assert product is not None
        product.name = query
    run = await start(guard_factory, "买" + query)
    before = await counts(guard_factory)
    with pytest.raises(PurchaseError) as rejected:
        await PostgresPortfolioBuyNow(guard_factory).buy(
            PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4()
        )
    assert rejected.value.code == "INVALID_PURCHASE"
    assert await counts(guard_factory) == before


@pytest.mark.parametrize("isolation_level", ["REPEATABLE READ", "SERIALIZABLE"])
async def test_new_purchase_refuses_isolation_that_can_retain_a_stale_candidate_snapshot(
    guard_factory: async_sessionmaker[AsyncSession], isolation_level: str,
) -> None:
    run = await start(guard_factory, "买耳机")
    engine = guard_factory.kw["bind"].execution_options(isolation_level=isolation_level)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    with pytest.raises(PurchaseError) as rejected:
        await PostgresPortfolioBuyNow(sessions).buy(
            PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, uuid4()
        )
    assert rejected.value.code == "PURCHASE_STORAGE_UNAVAILABLE"
    assert await counts(guard_factory) == (1, 1)
