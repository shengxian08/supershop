"""Demo-only single-product checkout with a durable synthetic payment job."""

# ruff: noqa: RUF001 -- localized task-panel messages are matched verbatim.

import re
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from pydantic import ValidationError
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseLine, PurchaseOrder, scope
from ecommerce_agent.execution.trace import traced
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    AgentSessionRow,
    ConversationTurnRow,
    OrderItemRow,
    OrderRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository, _digest
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    PurchaseReceiptRow,
    StockReservationRow,
)
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER, PORTFOLIO_SHIPPING
from ecommerce_agent.portfolio.purchase_intent import (
    PurchaseIntent,
    parse_purchase_intent,
    parse_purchase_quantity_reply,
    resolve_purchase_intent,
)
from ecommerce_agent.portfolio.purchasing import PAYMENT_PROVIDER, enqueue_synthetic_payment
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.reference_projection import project_references

MAX_QUANTITY = 5
MAX_AMOUNT_MINOR = 200_000


class PostgresPortfolioBuyNow:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory
        self._purchases = PostgresPurchasingRepository(factory)

    async def _references_before(
        self,
        session: AsyncSession,
        run: AgentRunRow,
    ) -> SessionReferences:
        # A session has at most 1000 turns. Replay the complete successful snapshot
        # history so dropping an old selection can never silently select another ID.
        snapshots = await session.scalars(
            select(ConversationTurnRow.presentation)
            .where(
                ConversationTurnRow.tenant_id == run.tenant_id,
                ConversationTurnRow.session_id == run.session_id,
                ConversationTurnRow.role == "assistant",
                ConversationTurnRow.sequence_no < run.session_version * 2 - 1,
                ConversationTurnRow.presentation.is_not(None),
            )
            .order_by(ConversationTurnRow.sequence_no)
        )
        references = SessionReferences()
        for snapshot in snapshots:
            references = project_references(references, Presentation.model_validate(snapshot))
        return references

    async def _intent(self, session: AsyncSession, run: AgentRunRow) -> PurchaseIntent | None:
        message = run.durable_message or ""
        direct = parse_purchase_intent(message)
        if direct is not None and direct.query != "这个":
            return direct
        if direct is not None and direct.query == "这个" and run.ui_context is not None:
            page = UiContext.model_validate(run.ui_context)
            selected = tuple(e for e in page.selection if e.kind == "product")
            if len(selected) == 1:
                return PurchaseIntent(direct.query, direct.quantity, selected[0].id)
            candidates = tuple(e for e in page.candidates if e.kind == "product")
            if not selected and len(candidates) == 1 and not page.truncated:
                return PurchaseIntent(direct.query, direct.quantity, candidates[0].id)
            if selected or candidates:
                return None
        conversation = await session.scalar(
            select(AgentSessionRow).where(
                AgentSessionRow.tenant_id == run.tenant_id,
                AgentSessionRow.id == run.session_id,
                AgentSessionRow.customer_id == run.customer_id,
                AgentSessionRow.actor_subject == run.actor_subject,
                AgentSessionRow.version == run.session_version,
            )
        )
        if conversation is None:
            return None
        references = SessionReferences.model_validate(conversation.references)
        # Older sessions predate focused_product_id. Recover the focus from saved
        # successful detail cards, never from model prose or an invented tool ID.
        if (
            references.focused_product_id is None
            and references.last_turn_intent == "product_detail"
        ):
            focused = (await self._references_before(session, run)).focused_product_id
            if focused in (*references.product_ids, *references.candidate_product_ids):
                references = references.model_copy(update={"focused_product_id": focused})
        previous = await session.scalar(
            select(AgentRunRow).where(
                AgentRunRow.tenant_id == run.tenant_id,
                AgentRunRow.session_id == run.session_id,
                AgentRunRow.customer_id == run.customer_id,
                AgentRunRow.actor_subject == run.actor_subject,
                AgentRunRow.session_version == run.session_version - 1,
                AgentRunRow.status == "succeeded",
            )
        )
        receipt = (
            None
            if previous is None
            else await session.get(
                PurchaseReceiptRow,
                (run.tenant_id, run.customer_id, run.actor_subject, previous.id),
            )
        )
        prior_references = None
        if direct is None and previous is not None and receipt is None:
            prior_intent = parse_purchase_intent(previous.durable_message or "")
            if prior_intent is not None and prior_intent.query == "这个":
                prior_references = await self._references_before(session, previous)
        return resolve_purchase_intent(
            message,
            references,
            previous_message=previous.durable_message if previous is not None else None,
            previous_purchase_completed=receipt is not None,
            previous_references=prior_references,
        )

    @staticmethod
    def _linked_operation(run: AgentRunRow) -> UUID | None:
        links: set[UUID] = set()
        if run.ui_context is not None:
            page = UiContext.model_validate(run.ui_context)
            if page.workflow_id is not None and page.workflow_id != run.id:
                links.add(page.workflow_id)
        if run.workflow_plan is not None:
            plan = WorkflowPlan.model_validate(run.workflow_plan)
            if plan.id != run.id:
                links.add(plan.id)
        if len(links) > 1:
            raise PurchaseError("PURCHASE_FORBIDDEN")
        return next(iter(links), None)

    async def _original_operation(
        self,
        session: AsyncSession,
        current: AgentRunRow,
        operation_id: UUID,
    ) -> AgentRunRow:
        if self._linked_operation(current) != operation_id:
            raise PurchaseError("PURCHASE_FORBIDDEN")
        original = await session.scalar(
            select(AgentRunRow)
            .where(
                AgentRunRow.tenant_id == current.tenant_id,
                AgentRunRow.id == operation_id,
                AgentRunRow.customer_id == current.customer_id,
                AgentRunRow.actor_subject == current.actor_subject,
            )
            .with_for_update(read=True)
        )
        if original is None or original.workflow_plan is None:
            raise PurchaseError("PURCHASE_FORBIDDEN")
        plan = WorkflowPlan.model_validate(original.workflow_plan)
        if plan.id != original.id or not any(
            step.kind == "cart_change" and step.operation == "purchase" for step in plan.steps
        ):
            raise PurchaseError("PURCHASE_FORBIDDEN")
        return original

    async def _continued_intent(
        self,
        session: AsyncSession,
        current: AgentRunRow,
        original: AgentRunRow,
    ) -> PurchaseIntent | None:
        message = current.durable_message or ""
        plan = WorkflowPlan.model_validate(original.workflow_plan)
        template = "继续处理原任务：" + plan.title
        if message.strip().startswith(template):
            remainder = message.strip()[len(template) :]
            if remainder in {"", "。", ".", "!"} or remainder.startswith("。本次选择："):
                # The old task panel appended entity labels to this exact
                # server-owned title. Neither the title nor those labels are
                # a new user instruction to change quantity or cancel buying.
                message = "继续"
        if re.search(
            r"(?:只|仅)(?:看|查看|查询|咨询)|"
            r"(?:不要|(?<!分)别|先不|暂不|不想|不再|不需要|取消|禁止|停止).{0,6}"
            r"(?:买|购买|下单|付款|支付|执行|操作|任务)",
            message,
        ):
            return None
        direct = parse_purchase_intent(message)
        if direct is not None:
            page = UiContext.model_validate(current.ui_context) if current.ui_context else None
            current_products = (
                tuple(
                    item for item in (*page.selection, *page.candidates) if item.kind == "product"
                )
                if page is not None
                else ()
            )
            if direct.query != "这个" or current_products:
                return await self._intent(session, current)
        quantity = parse_purchase_quantity_reply(message)
        if quantity is None:
            changed_quantity = re.fullmatch(
                r"\s*数量(?:改成|改为|调整为|为|是)\s*([1-5一二两三四五])\s*(?:件|个|副)?[。!]?\s*",
                message,
            )
            if changed_quantity is not None:
                quantity = parse_purchase_quantity_reply(changed_quantity.group(1) + "件")
        continuing = re.fullmatch(
            r"\s*(?:继续(?:处理|购买|这个任务|这项任务|处理原任务)?|重试|再试一次|好的|好|是的|确认)"
            r"\s*[。\uFF01!]?\s*",
            message,
        )
        if direct is None and quantity is None and continuing is None:
            return None
        initial = parse_purchase_intent(original.durable_message or "")
        current_page = UiContext.model_validate(current.ui_context) if current.ui_context else None
        selected = (
            tuple(item for item in current_page.selection if item.kind == "product")
            if current_page
            else ()
        )
        if initial is not None and selected:
            if len(selected) != 1:
                return None
            return PurchaseIntent(initial.query, quantity or initial.quantity, selected[0].id)
        intent = await self._intent(session, original)
        if intent is None:
            original_message = original.durable_message or ""
            initial = parse_purchase_intent(original_message)
            if initial is None or initial.query != "这个":
                return None
            # A later turn may have changed the live session references. Only
            # successful observations saved before the original request apply.
            intent = resolve_purchase_intent(
                original_message,
                await self._references_before(session, original),
            )
        if intent is None:
            return None
        return PurchaseIntent(
            intent.query,
            direct.quantity if direct else quantity if quantity else intent.quantity,
            intent.product_id,
        )

    async def recover(self, actor: ActorContext, run_id: UUID) -> UUID | None:
        """Find a committed synthetic purchase even when its Agent run failed later."""
        if actor != PORTFOLIO_CUSTOMER:
            return None
        who = scope(actor)
        try:
            async with self._factory() as session:
                operation_id = run_id
                receipt = await session.get(
                    PurchaseReceiptRow,
                    (who.tenant_id, who.customer_id, who.subject, run_id),
                )
                if receipt is None:
                    current = await session.scalar(
                        select(AgentRunRow).where(
                            AgentRunRow.tenant_id == who.tenant_id,
                            AgentRunRow.id == run_id,
                            AgentRunRow.customer_id == who.customer_id,
                            AgentRunRow.actor_subject == who.subject,
                        )
                    )
                    if current is None:
                        return None
                    linked = self._linked_operation(current)
                    if linked is None:
                        return None
                    try:
                        await self._original_operation(session, current, linked)
                    except PurchaseError as error:
                        if error.code == "PURCHASE_FORBIDDEN":
                            return None
                        raise
                    operation_id = linked
                    receipt = await session.get(
                        PurchaseReceiptRow,
                        (
                            who.tenant_id,
                            who.customer_id,
                            who.subject,
                            operation_id,
                        ),
                    )
                if receipt is None or receipt.kind != "checkout":
                    return None
                order_id = PurchaseOrder.model_validate(receipt.result).order_id
                payment = await session.scalar(
                    select(PaymentRow.id).where(
                        PaymentRow.tenant_id == who.tenant_id,
                        PaymentRow.customer_id == who.customer_id,
                        PaymentRow.actor_subject == who.subject,
                        PaymentRow.order_id == order_id,
                        PaymentRow.request_id == uuid5(operation_id, "portfolio-synthetic-payment"),
                        PaymentRow.provider_key == PAYMENT_PROVIDER,
                    )
                )
                if payment is None:
                    raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
                await self._purchases._owned_order(session, who, order_id)
                return order_id
        except (SQLAlchemyError, ValidationError, OSError) as error:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE") from error

    @traced("business", "Demo 购买校验与订单事务", inputs=("product_id", "quantity"))
    async def buy(
        self,
        actor: ActorContext,
        product_id: UUID,
        quantity: int,
        run_id: UUID,
        trace_id: UUID,
        *,
        operation_run_id: UUID | None = None,
    ) -> PurchaseOrder:
        if actor != PORTFOLIO_CUSTOMER:
            raise PurchaseError("PURCHASE_FORBIDDEN")
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, int)
            or not 1 <= quantity <= MAX_QUANTITY
        ):
            raise PurchaseError("INVALID_PURCHASE", reason="quantity")
        who = scope(actor)
        if operation_run_id is not None and not isinstance(operation_run_id, UUID):
            raise PurchaseError("PURCHASE_FORBIDDEN")
        operation_id = operation_run_id or run_id
        fingerprint = _digest(["portfolio-buy-now", str(product_id), quantity])
        db = self._purchases
        try:
            async with db._transaction() as session:
                await db._owner_lock(session, who)
                previous = (
                    await db._receipt(session, who, run_id, fingerprint)
                    if operation_id == run_id
                    else None
                )
                if previous is not None:
                    order_id = PurchaseOrder.model_validate(previous).order_id
                    checkout = await db._owned_order(session, who, order_id)
                    return await db._order_view(session, checkout)

                # Candidate reads must see commits that finished while SHARE was waiting.
                # Higher isolation can retain a pre-lock snapshot; never buy under it.
                if await session.scalar(text("SHOW transaction_isolation")) != "read committed":
                    raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")

                # Serialize purchase commit with cancellation and terminal run transitions.
                # Once a terminal run has no receipt, recovery may safely permit a new request.
                run = await session.scalar(
                    select(AgentRunRow)
                    .where(
                        AgentRunRow.tenant_id == who.tenant_id,
                        AgentRunRow.id == run_id,
                        AgentRunRow.customer_id == who.customer_id,
                        AgentRunRow.actor_subject == who.subject,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                now = await db._clock(session)
                if (
                    run is None
                    or run.status != "running"
                    or run.cancel_requested
                    or run.execution_deadline_at <= now
                ):
                    raise PurchaseError("PURCHASE_FORBIDDEN")

                original: AgentRunRow | None = None
                linked = self._linked_operation(run)
                if linked is not None:
                    if operation_run_id is not None and operation_run_id != linked:
                        raise PurchaseError("PURCHASE_FORBIDDEN")
                    operation_id = linked
                if operation_id != run_id:
                    original = await self._original_operation(session, run, operation_id)
                    previous = await db._receipt(session, who, operation_id, fingerprint)
                    if previous is not None:
                        checkout = await db._owned_order(
                            session,
                            who,
                            PurchaseOrder.model_validate(previous).order_id,
                        )
                        return await db._order_view(session, checkout)
                intent = (
                    await self._intent(session, run)
                    if original is None
                    else await self._continued_intent(session, run, original)
                )
                if intent is None:
                    raise PurchaseError("INVALID_PURCHASE", reason="intent")
                if intent.quantity != quantity:
                    raise PurchaseError("INVALID_PURCHASE", reason="quantity")
                # Freeze the candidate set until commit: publish, rename and create
                # all acquire ROW EXCLUSIVE, conflicting with this SHARE lock.
                await session.execute(text("LOCK TABLE products IN SHARE MODE"))
                product = await db._product(session, who, product_id, buy=True)
                if intent.product_id is not None:
                    if intent.product_id != product_id:
                        raise PurchaseError("INVALID_PURCHASE", reason="product")
                else:
                    query = intent.query.lower()
                    candidates = (
                        await session.scalars(
                            select(ProductRow.id)
                            .where(
                                ProductRow.tenant_id == who.tenant_id,
                                ProductRow.is_active.is_(True),
                                ProductRow.archived_at.is_(None),
                                or_(
                                    func.lower(ProductRow.name).contains(query, autoescape=True),
                                    func.lower(ProductRow.sku) == query,
                                ),
                            )
                            .limit(2)
                        )
                    ).all()
                    if candidates != [product_id] or not (
                        intent.query.casefold() in product.name.casefold()
                        or intent.query.casefold() == product.sku.casefold()
                    ):
                        raise PurchaseError("INVALID_PURCHASE", reason="product")
                stock = await db._inventory(session, who, product_id)
                amount = product.price_minor * quantity
                if product.currency != "CNY" or not 0 < amount <= MAX_AMOUNT_MINOR:
                    raise PurchaseError("INVALID_PURCHASE", reason="amount")
                if stock.on_hand - stock.reserved < quantity:
                    raise PurchaseError("STOCK_INSUFFICIENT")
                pending = await session.scalar(
                    select(func.count())
                    .select_from(CheckoutRow)
                    .where(
                        CheckoutRow.tenant_id == who.tenant_id,
                        CheckoutRow.customer_id == who.customer_id,
                        CheckoutRow.actor_subject == who.subject,
                        CheckoutRow.reservation_status == "held",
                    )
                )
                if (pending or 0) >= 20:
                    raise PurchaseError("PURCHASE_CAPACITY")

                now, order_id = await db._clock(session), uuid4()
                order_no = "EC-" + order_id.hex.upper()
                line = PurchaseLine(
                    product_id=product_id,
                    sku=product.sku,
                    name=product.name,
                    quantity=quantity,
                    unit_price_minor=product.price_minor,
                    line_total_minor=amount,
                    currency="CNY",
                )
                session.add(
                    OrderRow(
                        tenant_id=who.tenant_id,
                        id=order_id,
                        customer_id=who.customer_id,
                        order_no=order_no,
                        status="pending_payment",
                        created_at=now,
                        currency="CNY",
                        total_amount_minor=amount,
                    )
                )
                await session.flush()
                checkout = CheckoutRow(
                    tenant_id=who.tenant_id,
                    order_id=order_id,
                    customer_id=who.customer_id,
                    actor_subject=who.subject,
                    trace_id=trace_id,
                    shipping=PORTFOLIO_SHIPPING,
                    items=[line.model_dump(mode="json")],
                    created_at=now,
                    expires_at=now + timedelta(minutes=15),
                    reservation_status="held",
                )
                session.add(checkout)
                session.add(
                    OrderItemRow(
                        tenant_id=who.tenant_id,
                        order_id=order_id,
                        line_no=1,
                        sku_snapshot=product.sku,
                        product_name_snapshot=product.name,
                        quantity=quantity,
                        unit_price_minor=product.price_minor,
                    )
                )
                session.add(
                    StockReservationRow(
                        tenant_id=who.tenant_id,
                        order_id=order_id,
                        product_id=product_id,
                        quantity=quantity,
                    )
                )
                await db._event(
                    session, who, stock, trace_id, "reserve", 0, quantity, order_no=order_no
                )
                await session.flush()
                await enqueue_synthetic_payment(
                    session, who, checkout,
                    uuid5(operation_id, "portfolio-synthetic-payment"), now,
                )
                result = await db._order_view(session, checkout)
                await db._save_receipt(session, who, operation_id, fingerprint, "checkout", result)
                return result
        except (SQLAlchemyError, ValidationError, OSError) as error:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE") from error
