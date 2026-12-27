from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest

from ecommerce_agent import bootstrap
from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.interaction import UiEntity, WorkflowPlan, WorkflowStep
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.api.dependencies import ApiDependencies, StaticActorResolver
from ecommerce_agent.commerce.purchasing import (
    PurchaseError,
    PurchaseLine,
    PurchaseOrder,
    PurchaseRejectionReason,
    ShippingAddress,
)
from ecommerce_agent.core.settings import Settings
from ecommerce_agent.infrastructure.database.readiness import PostgresReadinessProbe
from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_BUY_ANSWER,
    PORTFOLIO_CUSTOMER,
    PORTFOLIO_MERCHANT,
    PORTFOLIO_PRODUCT_ID,
)
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.portfolio_buy_now import PortfolioBuyNowTool
from ecommerce_agent.tools.contracts import ExecutableTool, ToolCallRequest, ToolContext
from ecommerce_agent.tools.errors import ToolRejectedError
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry


class Buyer:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    async def buy(
        self, actor: ActorContext, product_id: UUID, quantity: int,
        run_id: UUID, trace_id: UUID,
    ) -> PurchaseOrder:
        self.calls.append((actor, product_id, quantity, run_id, trace_id))
        now = datetime.now(UTC)
        return PurchaseOrder(
            order_id=uuid4(), order_no="EC-DEMO", status="pending_payment", currency="CNY",
            total_amount_minor=29_900 * quantity,
            items=(PurchaseLine(product_id=product_id, sku="QL-ANC-01", name="青岚降噪耳机",
                                quantity=quantity, unit_price_minor=29_900,
                                line_total_minor=29_900 * quantity, currency="CNY"),),
            shipping=ShippingAddress(recipient="合成顾客", phone="000", country="CN",
                                    region="演示省", city="演示市", address_line="合成路 1 号",
                                    postal_code="000000"),
            created_at=now, expires_at=now + timedelta(minutes=15), cancelled_reason=None,
        )


class UnavailableBuyer(Buyer):
    def __init__(self, error: PurchaseError | None = None) -> None:
        super().__init__()
        self.error = error or PurchaseError("STOCK_INSUFFICIENT")

    async def buy(
        self, actor: ActorContext, product_id: UUID, quantity: int,
        run_id: UUID, trace_id: UUID,
    ) -> PurchaseOrder:
        raise self.error


@pytest.mark.asyncio
async def test_buy_now_passes_stable_operation_without_replacing_current_run() -> None:
    class ContinuingBuyer(Buyer):
        async def buy(
            self, actor: ActorContext, product_id: UUID, quantity: int,
            run_id: UUID, trace_id: UUID, *, operation_run_id: UUID | None = None,
        ) -> PurchaseOrder:
            self.calls.append((run_id, operation_run_id))
            return await super().buy(actor, product_id, quantity, run_id, trace_id)

    buyer = ContinuingBuyer()
    current, original, trace = uuid4(), uuid4(), uuid4()
    await PortfolioBuyNowTool(buyer).invoke(
        context=ToolContext(
            PORTFOLIO_CUSTOMER, trace_id=trace, run_id=current, operation_run_id=original,
        ),
        arguments={"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 1},
    )
    assert buyer.calls[0] == (current, original)


@pytest.mark.asyncio
async def test_runtime_existing_order_disables_buying_again_while_payment_is_pending() -> None:
    buyer = Buyer()
    root = WorkflowPlan(id=uuid4(), title="购买", status="running", steps=(WorkflowStep(
        id="buy", kind="cart_change", operation="purchase", title="购买", status="running",
        target=UiEntity(kind="order", id=uuid4()),
    ),))
    runner = AgentRuntime(
        model_provider=ScriptedModelProvider((
            ModelToolCall(request=ToolCallRequest(
                tool_call_id="repeat", name="portfolio_buy_now",
                arguments={"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 1},
            )),
            ModelAnswer(content="原购买请求仍在处理中。"),
        )),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(ToolRegistry((PortfolioBuyNowTool(buyer),)),
                                   ToolExecutorOptions(1, 8192)),
        options=AgentRuntimeOptions(4, 3, 10, 2, 8192),
    )
    run = uuid4()
    await runner.run(
        run_id=run, user_message="买这个", workflow=root,
        tool_context=ToolContext(PORTFOLIO_CUSTOMER, trace_id=uuid4(), run_id=run),
    )
    assert buyer.calls == []


@pytest.mark.asyncio
async def test_buy_now_reports_observed_stock_failure_in_chinese() -> None:
    with pytest.raises(ToolRejectedError) as rejected:
        await PortfolioBuyNowTool(UnavailableBuyer()).invoke(
            context=ToolContext(PORTFOLIO_CUSTOMER, trace_id=uuid4(), run_id=uuid4()),
            arguments={"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 1},
        )
    assert rejected.value.code == "STOCK_INSUFFICIENT"
    assert "库存不足" in rejected.value.message
    assert rejected.value.retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "code", "message_part"), [
    ("intent", "PURCHASE_INTENT_INVALID", "哪件商品"),
    ("quantity", "PURCHASE_QUANTITY_MISMATCH", "确认购买数量"),
    ("product", "PURCHASE_PRODUCT_MISMATCH", "选择商品或告诉我名称"),
    ("amount", "PURCHASE_AMOUNT_LIMIT", "2000"),
])
async def test_buy_now_translates_bounded_invalid_purchase_reason(
    reason: PurchaseRejectionReason, code: str, message_part: str,
) -> None:
    error = PurchaseError("INVALID_PURCHASE", reason=reason)
    with pytest.raises(ToolRejectedError) as rejected:
        await PortfolioBuyNowTool(UnavailableBuyer(error)).invoke(
            context=ToolContext(PORTFOLIO_CUSTOMER, trace_id=uuid4(), run_id=uuid4()),
            arguments={"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 1},
        )
    assert rejected.value.code == code
    assert message_part in rejected.value.message


@pytest.mark.asyncio
async def test_buy_now_tool_uses_trusted_customer_and_persisted_run() -> None:
    buyer = Buyer()
    tool = PortfolioBuyNowTool(buyer)
    run, trace = uuid4(), uuid4()
    result = await tool.invoke(
        context=ToolContext(PORTFOLIO_CUSTOMER, trace_id=trace, run_id=run),
        arguments={"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 1},
    )
    assert buyer.calls == [(PORTFOLIO_CUSTOMER, PORTFOLIO_PRODUCT_ID, 1, run, trace)]
    assert result.order_no == "EC-DEMO"
    assert result.status == "pending_payment"


@pytest.mark.asyncio
async def test_buy_now_tool_rejects_merchant_before_calling_repository() -> None:
    buyer = Buyer()
    tool = PortfolioBuyNowTool(buyer)
    with pytest.raises(ToolRejectedError) as denied:
        await tool.invoke(
            context=ToolContext(PORTFOLIO_MERCHANT, trace_id=uuid4(), run_id=uuid4()),
            arguments={"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 1},
        )
    assert denied.value.code == "PURCHASE_FORBIDDEN"
    assert buyer.calls == []


@pytest.mark.asyncio
async def test_buy_now_tool_is_registered_only_when_portfolio_composition_requests_it() -> None:
    engine = build_async_engine(DatabaseOptions(
        url="postgresql+asyncpg://unused:unused@127.0.0.1:5432/unused"
    ))
    settings = Settings()
    readiness = PostgresReadinessProbe(engine=engine, timeout_seconds=2)
    def compose(extra_tools: tuple[ExecutableTool, ...] = ()) -> ApiDependencies:
        return bootstrap._compose_api_dependencies(
            engine=engine,
            model_provider=PortfolioDemoProvider(),
            actor_resolver=StaticActorResolver(PORTFOLIO_CUSTOMER),
            runtime_options=bootstrap._runtime_options(settings),
            tool_options=bootstrap._tool_options(settings),
            readiness_probe=readiness,
            extra_tools=extra_tools,
        )

    def names(dependencies: ApiDependencies) -> set[str]:
        runner = cast(AgentRuntime, dependencies.agent_chat_service._runner)
        return {item.name for item in runner._tool_executor.definitions()}

    try:
        standard = compose()
        portfolio = compose((PortfolioBuyNowTool(Buyer()),))
        assert "portfolio_buy_now" not in names(standard)
        assert "portfolio_buy_now" in names(portfolio)
    finally:
        await readiness.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_successful_purchase_finishes_run_without_another_model_call() -> None:
    buyer = Buyer()
    provider = ScriptedModelProvider((ModelToolCall(request=ToolCallRequest(
        tool_call_id="buy", name="portfolio_buy_now",
        arguments={"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 1},
    )),))
    settings = Settings()
    run_id = uuid4()
    runner = AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry((PortfolioBuyNowTool(buyer),)), bootstrap._tool_options(settings)
        ),
        options=bootstrap._runtime_options(settings),
        terminal_tool_answers={
            "portfolio_buy_now": PORTFOLIO_BUY_ANSWER
        },
    )
    result = await runner.run(
        run_id=run_id,
        user_message="我想买耳机",
        tool_context=ToolContext(PORTFOLIO_CUSTOMER, trace_id=uuid4(), run_id=run_id),
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.answer == PORTFOLIO_BUY_ANSWER
    assert result.model_steps == 1 and result.tool_calls == 1
    assert len(provider.requests) == 1
    assert result.presentation is not None
    assert result.presentation.blocks[0].kind == "portfolio_purchase"
    assert len(buyer.calls) == 1


@pytest.mark.asyncio
async def test_rejected_purchase_does_not_use_terminal_success_answer() -> None:
    buyer = Buyer()
    provider = ScriptedModelProvider((
        ModelToolCall(request=ToolCallRequest(
            tool_call_id="buy", name="portfolio_buy_now",
            arguments={"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 1},
        )),
        ModelAnswer(content="购买未完成。"),
    ))
    settings = Settings()
    run_id = uuid4()
    runner = AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry((PortfolioBuyNowTool(buyer),)), bootstrap._tool_options(settings)
        ),
        options=bootstrap._runtime_options(settings),
        terminal_tool_answers={"portfolio_buy_now": "合成订单已创建。"},
    )
    result = await runner.run(
        run_id=run_id,
        user_message="我想买耳机",
        tool_context=ToolContext(PORTFOLIO_MERCHANT, trace_id=uuid4(), run_id=run_id),
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.answer == "购买未完成。"
    assert result.presentation is None
    assert len(provider.requests) == 2
    assert buyer.calls == []
