"""Tenant and owner scoped workflow reads with current business state projection."""

import re
from dataclasses import replace
from typing import Any, cast
from uuid import UUID, uuid5

from pydantic import ValidationError
from sqlalchemy import ColumnElement, String, and_, func, not_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.agent.models.interaction import (
    DispatchCandidate,
    DispatchContext,
    UiContext,
    WorkflowPlan,
    WorkflowProposal,
    WorkflowStep,
)
from ecommerce_agent.agent.runtime.dispatch import (
    carrier_input,
    resume_supplement,
    selection_positions,
)
from ecommerce_agent.commerce.agent_workflows import (
    WorkflowError,
    WorkflowEvidence,
    WorkflowPage,
    managed_refund_step,
    merchant_access_allowed,
    project_workflow,
)
from ecommerce_agent.commerce.dispatch_proposals import dispatch_batch_request_id
from ecommerce_agent.commerce.fulfillment import FulfillmentView
from ecommerce_agent.commerce.run_proposals import ProposalKind
from ecommerce_agent.execution.models import StepDisplay
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.agent_task_models import AgentAfterSaleProposalRow
from ecommerce_agent.infrastructure.database.cart_proposal_models import CartProposalRow
from ecommerce_agent.infrastructure.database.dispatch_proposal_models import DispatchProposalRow
from ecommerce_agent.infrastructure.database.execution_models import ExecutionStepRow
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    CatalogMembershipRow,
    CatalogProposalRow,
    ImageJobRow,
    ImageProposalRow,
    OrderRow,
    ProductRow,
    ShipmentRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    PurchaseReceiptRow,
)
from ecommerce_agent.portfolio.purchase_intent import parse_purchase_intent
from ecommerce_agent.security.actor import ActorContext

_PROPOSALS: dict[str, tuple[ProposalKind, Any]] = {
    "catalog_change": ("catalog", CatalogProposalRow),
    "cart_change": ("cart", CartProposalRow),
    "dispatch": ("dispatch", DispatchProposalRow),
    "image_task": ("image", ImageProposalRow),
    "aftersale_request": ("aftersale", AgentAfterSaleProposalRow),
}


def _uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value)) if value is not None else None
    except (ValueError, AttributeError):
        return None


def _owned(actor: ActorContext) -> ColumnElement[bool]:
    return and_(
        AgentRunRow.tenant_id == actor.tenant_id,
        AgentRunRow.customer_id == actor.customer_id,
        AgentRunRow.actor_subject == actor.subject,
    )


async def restore_legacy_dispatch(
    session: AsyncSession, actor: ActorContext, root: AgentRunRow, plan: WorkflowPlan,
    family: tuple[AgentRunRow, ...],
) -> WorkflowPlan:
    """Recover only this actor's workflow family and verified, complete shown records."""
    if (plan.dispatch_context is not None or plan.task_mode != "merchant_ops"
            or not any(step.kind == "dispatch" for step in plan.steps)):
        return plan
    family = tuple(row for row in family if row.status != "running")
    carrier: str | None = None
    revision = 1
    amendments: list[tuple[AgentRunRow, str]] = []
    for history_row in reversed(family):
        if history_row.durable_message is None:
            continue
        amendment = resume_supplement(
            history_row.durable_message.partition("\n\n附件\uff1a")[0], plan,
        )
        amendments.append((history_row, amendment))
        explicit = carrier_input(amendment)
        if explicit and explicit != carrier:
            revision += int(carrier is not None)
            carrier = explicit
        elif history_row.id != root.id and re.search(r"重新准备", amendment):
            revision += 1
    rows = tuple(await session.scalars(select(ExecutionStepRow).join(AgentRunRow, and_(
        ExecutionStepRow.tenant_id == AgentRunRow.tenant_id,
        ExecutionStepRow.run_id == AgentRunRow.id,
    )).where(
        _owned(actor), AgentRunRow.id.in_(tuple(row.id for row in family)),
        ExecutionStepRow.kind == "tool", ExecutionStepRow.tool_name == "list_managed_orders",
        ExecutionStepRow.access == "manager", ExecutionStepRow.status == "succeeded",
    ).order_by(ExecutionStepRow.completed_at.desc(), ExecutionStepRow.sequence.desc()).limit(20)))
    candidates: tuple[DispatchCandidate, ...] = ()
    source = "missing-candidates"
    shown_at = None
    for row in rows:
        try:
            display = StepDisplay.model_validate(row.display)
            if display.truncated or not display.output:
                break
            header = {field.key: field.value for field in display.output[0].fields}
            records = [{field.key: field.value for field in record.fields}
                       for record in display.output[1:]]
            if (header.get("returned_count") != len(records) or len(records) > 20
                    or type(header.get("has_more")) is not bool):
                break
            candidates = tuple(DispatchCandidate(order_id=UUID(str(record.get("order_id"))),
                order_no=str(record.get("order_no") or ""), ordinal=index + 1)
                for index, record in enumerate(records))
            if (len({item.order_id for item in candidates}) != len(candidates)
                    or len({item.order_no for item in candidates}) != len(candidates)):
                candidates = ()
                break
            source = f"{row.run_id}:{row.sequence}:{row.finish_fingerprint}"
            shown_at = row.completed_at
            break
        except (ValueError, TypeError):
            candidates = ()
            break
    selected: tuple[UUID, ...] = ()
    for amendment_row, amendment in amendments:
        if shown_at is None or amendment_row.created_at <= shown_at:
            continue
        positions = selection_positions(amendment)
        if positions is not None:
            selected = tuple(candidates[position - 1].order_id for position in positions) if (
                len(positions) <= 8
                and all(1 <= position <= len(candidates) for position in positions)) else ()
    # Historic display records contain counts, not a verified continuation cursor.
    # Keep their shown ordinals; refreshing can obtain a current paginated view.
    context = DispatchContext(revision=revision, carrier=carrier, tracking_mode="manual",
        candidate_snapshot_id=uuid5(root.id, "legacy-dispatch:" + source), candidates=candidates,
        has_more=False, next_cursor=None, selected_order_ids=selected)
    return plan.model_copy(update={"dispatch_context": context})


class PostgresWorkflowRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(factory)

    async def _role(self, session: AsyncSession, actor: ActorContext) -> str | None:
        return cast(
            str | None,
            await session.scalar(
                select(CatalogMembershipRow.role)
                .where(
                    CatalogMembershipRow.tenant_id == actor.tenant_id,
                    CatalogMembershipRow.customer_id == actor.customer_id,
                    CatalogMembershipRow.actor_subject == actor.subject,
                    CatalogMembershipRow.is_active.is_(True),
                )
                .with_for_update(read=True)
            ),
        )

    async def _root(
        self, session: AsyncSession, actor: ActorContext, workflow_id: UUID
    ) -> AgentRunRow:
        row = await session.scalar(
            select(AgentRunRow).where(
                _owned(actor),
                AgentRunRow.id == workflow_id,
                or_(
                    AgentRunRow.ui_context["workflow_id"].astext.is_(None),
                    AgentRunRow.ui_context["workflow_id"].astext == str(workflow_id),
                ),
                AgentRunRow.workflow_plan.is_not(None),
                AgentRunRow.workflow_plan["id"].astext == AgentRunRow.id.cast(String),
            )
        )
        if row is None:
            raise WorkflowError("WORKFLOW_NOT_FOUND")
        return row

    @staticmethod
    def _plan(row: AgentRunRow, root_id: UUID) -> WorkflowPlan | None:
        try:
            plan = WorkflowPlan.model_validate(row.workflow_plan)
        except ValidationError:
            return None
        return plan if plan.id == root_id else None

    async def _project(
        self,
        session: AsyncSession,
        actor: ActorContext,
        root: AgentRunRow,
        role: str | None,
    ) -> WorkflowPlan:
        original = self._plan(root, root.id)
        if original is None:
            raise WorkflowError("WORKFLOW_NOT_FOUND")
        if not merchant_access_allowed(original, role):
            raise WorkflowError("WORKFLOW_ACCESS_DENIED")
        family = (
            await session.scalars(
                select(AgentRunRow)
                .where(
                    _owned(actor),
                    or_(
                        AgentRunRow.id == root.id,
                        AgentRunRow.ui_context["workflow_id"].astext == str(root.id),
                        AgentRunRow.workflow_plan["id"].astext == str(root.id),
                    ),
                )
                .order_by(AgentRunRow.created_at.desc(), AgentRunRow.id.desc())
            )
        ).all()
        source = next(
            (
                row
                for row in family
                if row.status != "running" and (plan := self._plan(row, root.id)) is not None
            ),
            root,
        )
        plan = self._plan(source, root.id) or original
        if not merchant_access_allowed(plan, role):
            raise WorkflowError("WORKFLOW_ACCESS_DENIED")
        plan = await restore_legacy_dispatch(session, actor, root, plan, tuple(family))
        evidence: dict[str, WorkflowEvidence] = {}
        run_ids = tuple(row.id for row in family)
        for step in plan.steps:
            if (step.kind == "cart_change" and step.operation == "purchase") or (
                step.kind == "order_lookup" and step.target is not None
            ):
                fact = await self._purchase(session, actor, run_ids, step)
                if fact is not None:
                    evidence[step.id] = fact
            elif step.kind in _PROPOSALS:
                expected_request = None
                if (step.kind == "dispatch" and step.target is not None
                        and plan.dispatch_context is not None
                        and plan.dispatch_context.tracking_mode == "synthetic_auto"):
                    expected_request = dispatch_batch_request_id(
                        plan.id, step.target.id, plan.dispatch_context.revision,
                    )
                fact = await self._proposal(session, actor, run_ids, step, expected_request)
                if fact is not None:
                    evidence[step.id] = fact
            elif step.kind in {"refund_lookup", "refund_recovery"}:
                fact = await self._refund(session, actor, step, managed_refund_step(plan, step))
                if fact is not None:
                    evidence[step.id] = fact
        return project_workflow(plan, evidence, purchase_only=self._purchase_only(source))

    @staticmethod
    def _purchase_only(source: AgentRunRow) -> bool:
        # Legacy planners sometimes added a targetless order read to a single
        # purchase. Only this narrow source can bind that follow-up implicitly.
        message = source.durable_message
        if not message or "订单" in message or "order" in message.casefold():
            return False
        if parse_purchase_intent(message) is None:
            return False
        if source.ui_context:
            try:
                context = UiContext.model_validate(source.ui_context)
            except ValidationError:
                return False
            if any(item.kind != "product" for item in (*context.selection, *context.candidates)):
                return False
        return True

    async def _purchase(
        self,
        session: AsyncSession,
        actor: ActorContext,
        runs: tuple[UUID, ...],
        step: WorkflowStep,
    ) -> WorkflowEvidence | None:
        if step.target is None or step.target.kind != "order":
            return None
        receipt = await session.scalar(
            select(PurchaseReceiptRow.request_id)
            .where(
                PurchaseReceiptRow.tenant_id == actor.tenant_id,
                PurchaseReceiptRow.customer_id == actor.customer_id,
                PurchaseReceiptRow.actor_subject == actor.subject,
                PurchaseReceiptRow.request_id.in_(runs),
                PurchaseReceiptRow.kind == "checkout",
                PurchaseReceiptRow.result["order_id"].astext == str(step.target.id),
            )
            .limit(1)
        )
        if receipt is None:
            return None
        checkout = await session.scalar(
            select(CheckoutRow).where(
                CheckoutRow.tenant_id == actor.tenant_id,
                CheckoutRow.order_id == step.target.id,
                CheckoutRow.customer_id == actor.customer_id,
                CheckoutRow.actor_subject == actor.subject,
            )
        )
        order = await session.get(OrderRow, (actor.tenant_id, step.target.id))
        if checkout is None or order is None or order.customer_id != actor.customer_id:
            return None
        payment = await session.scalar(
            select(PaymentRow).where(
                PaymentRow.tenant_id == actor.tenant_id,
                PaymentRow.order_id == step.target.id,
                PaymentRow.customer_id == actor.customer_id,
                PaymentRow.actor_subject == actor.subject,
                PaymentRow.amount_minor == order.total_amount_minor,
                PaymentRow.currency == order.currency,
            )
        )
        return WorkflowEvidence(
            order_id=order.id,
            order_status=order.status,
            payment_state=payment.state if payment else None,
            has_order_receipt=True,
        )

    async def _proposal(
        self,
        session: AsyncSession,
        actor: ActorContext,
        runs: tuple[UUID, ...],
        step: WorkflowStep,
        expected_request: UUID | None = None,
    ) -> WorkflowEvidence | None:
        # A correction needs its own business receipt; the original proposal is
        # still a historical step even when no replacement could be prepared.
        if step.proposal is None and step.id.endswith("-amendment"):
            return None
        kind, table = _PROPOSALS[step.kind]
        query = select(table).where(
            table.tenant_id == actor.tenant_id,
            table.customer_id == actor.customer_id,
            table.actor_subject == actor.subject,
            table.source_run_id.in_(runs),
        )
        if step.proposal is not None:
            if step.proposal.kind != kind:
                return None
            query = query.where(table.id == step.proposal.proposal_id)
        else:
            if kind == "dispatch" and expected_request is not None:
                query = query.where(table.client_request_id == expected_request)
            if step.target is not None:
                if kind == "catalog":
                    query = query.where(
                        table.input_snapshot["product_id"].astext == str(step.target.id)
                    )
                elif kind == "cart":
                    query = query.where(table.product_id == step.target.id)
                elif kind in {"dispatch", "aftersale"}:
                    query = query.where(table.order_id == step.target.id)
            if kind == "catalog" and step.operation is not None:
                query = query.where(table.input_snapshot["operation"].astext == step.operation)
        rows = (
            await session.scalars(query.order_by(table.created_at.desc(), table.id.desc()).limit(2))
        ).all()
        # Missing references cannot choose arbitrarily between two operations of the same kind.
        if len(rows) != 1:
            return None
        row = rows[0]
        now = await session.scalar(select(func.clock_timestamp()))
        state = "expired" if row.status == "pending" and row.expires_at <= now else row.status
        fact = WorkflowEvidence(
            proposal=WorkflowProposal(kind=kind, proposal_id=row.id),
            proposal_status=state,
        )
        if kind == "catalog":
            result = row.result_snapshot or {}
            product_id = _uuid(result.get("product_id") or row.input_snapshot.get("product_id"))
            product = (
                await session.get(ProductRow, (actor.tenant_id, product_id))
                if product_id is not None
                else None
            )
            fact = replace(
                fact,
                operation=row.input_snapshot.get("operation"),
                published=(
                    product is not None and product.is_active and product.archived_at is None
                ),
            )
        elif kind == "image" and row.job_id is not None:
            job = await session.scalar(
                select(ImageJobRow).where(
                    ImageJobRow.tenant_id == actor.tenant_id,
                    ImageJobRow.id == row.job_id,
                    ImageJobRow.customer_id == actor.customer_id,
                    ImageJobRow.actor_subject == actor.subject,
                )
            )
            fact = replace(fact, job_status=job.status if job else None)
        elif kind == "dispatch":
            order = await session.get(OrderRow, (actor.tenant_id, row.order_id))
            proof = False
            try:
                result = FulfillmentView.model_validate(row.result_snapshot)
                shipment = result.shipment
                stored = await session.get(ShipmentRow, (actor.tenant_id, shipment.shipment_id)) \
                    if shipment else None
                proof = bool(row.finished_at is not None and result.order_id == row.order_id
                    and shipment and stored and stored.order_id == row.order_id
                    and shipment.carrier == stored.carrier == row.input_snapshot.get("carrier")
                    and shipment.tracking_number == stored.tracking_number
                    == row.input_snapshot.get("tracking_number")
                    and any(event.operation == "dispatch" for event in result.events))
            except (ValueError, TypeError):
                pass
            fact = replace(fact, order_status=order.status if order else None,
                           has_dispatch_receipt=proof)
        elif kind == "aftersale" and row.result_snapshot is not None:
            case_id = _uuid(row.result_snapshot.get("case_id"))
            case = (
                await session.scalar(
                    select(AfterSaleRow).where(
                        AfterSaleRow.tenant_id == actor.tenant_id,
                        AfterSaleRow.id == case_id,
                        AfterSaleRow.customer_id == actor.customer_id,
                        AfterSaleRow.actor_subject == actor.subject,
                    )
                )
                if case_id
                else None
            )
            if case is not None:
                fact = replace(fact, case_id=case.id, case_status=case.status)
        return fact

    async def _refund(
        self,
        session: AsyncSession,
        actor: ActorContext,
        step: WorkflowStep,
        merchant: bool,
    ) -> WorkflowEvidence | None:
        target = step.target
        if target is None or target.kind not in {"refund", "aftersale", "order"}:
            return None
        query = (
            select(AfterSaleRow, RefundRow)
            .outerjoin(
                RefundRow,
                and_(
                    RefundRow.tenant_id == AfterSaleRow.tenant_id,
                    RefundRow.case_id == AfterSaleRow.id,
                ),
            )
            .where(AfterSaleRow.tenant_id == actor.tenant_id)
        )
        if not merchant:
            query = query.where(
                AfterSaleRow.customer_id == actor.customer_id,
                AfterSaleRow.actor_subject == actor.subject,
            )
        if target.kind == "refund":
            query = query.where(RefundRow.id == target.id)
        elif target.kind == "aftersale":
            query = query.where(AfterSaleRow.id == target.id)
        else:
            query = query.where(AfterSaleRow.order_id == target.id)
        found = (
            await session.execute(query.order_by(AfterSaleRow.created_at.desc()).limit(1))
        ).first()
        if found is None:
            return None
        case, refund = found
        return WorkflowEvidence(
            case_id=case.id, case_status=case.status, refund_state=refund.state if refund else None
        )

    async def get(self, actor: ActorContext, workflow_id: UUID) -> WorkflowPlan:
        try:
            async with self._db._transaction() as session:
                root = await self._root(session, actor, workflow_id)
                return await self._project(session, actor, root, await self._role(session, actor))
        except (SQLAlchemyError, TimeoutError):
            raise WorkflowError("WORKFLOW_STORAGE_UNAVAILABLE") from None

    async def list(self, actor: ActorContext, cursor: UUID | None = None) -> WorkflowPage:
        try:
            async with self._db._transaction() as session:
                role = await self._role(session, actor)
                query = select(AgentRunRow).where(
                    _owned(actor),
                    AgentRunRow.workflow_plan.is_not(None),
                    AgentRunRow.workflow_plan["id"].astext == AgentRunRow.id.cast(String),
                    or_(
                        AgentRunRow.ui_context["workflow_id"].astext.is_(None),
                        AgentRunRow.ui_context["workflow_id"].astext == AgentRunRow.id.cast(String),
                    ),
                )
                managed_order = AgentRunRow.workflow_plan["steps"].contains(
                    [
                        {"operation": "managed_order"},
                    ]
                )
                merchant = or_(
                    managed_order,
                    AgentRunRow.task_mode == "merchant_ops",
                    AgentRunRow.workflow_plan["task_mode"].astext == "merchant_ops",
                    *(
                        AgentRunRow.workflow_plan["steps"].contains([{"kind": kind}])
                        for kind in (
                            "catalog_change",
                            "dispatch",
                            "image_task",
                            "refund_recovery",
                        )
                    ),
                    AgentRunRow.workflow_plan["steps"].contains(
                        [
                            {"kind": "refund_lookup", "operation": "managed_refund"},
                        ]
                    ),
                )
                if role not in {"catalog_editor", "catalog_manager"}:
                    query = query.where(not_(func.coalesce(merchant, False)))
                elif role != "catalog_manager":
                    query = query.where(
                        not_(
                            func.coalesce(
                                or_(
                                    managed_order,
                                    *(
                                        AgentRunRow.workflow_plan["steps"].contains(
                                            [{"kind": kind}]
                                        )
                                        for kind in ("dispatch", "refund_recovery")
                                    ),
                                    AgentRunRow.workflow_plan["steps"].contains(
                                        [
                                            {
                                                "kind": "refund_lookup",
                                                "operation": "managed_refund",
                                            },
                                        ]
                                    ),
                                    and_(
                                        or_(
                                            AgentRunRow.task_mode == "merchant_ops",
                                            AgentRunRow.workflow_plan["task_mode"].astext
                                            == "merchant_ops",
                                        ),
                                        AgentRunRow.workflow_plan["steps"].contains(
                                            [{"kind": "refund_lookup"}]
                                        ),
                                    ),
                                ),
                                False,
                            )
                        )
                    )
                if cursor is not None:
                    query = query.where(AgentRunRow.id < cursor)
                roots = (
                    await session.scalars(query.order_by(AgentRunRow.id.desc()).limit(21))
                ).all()
                items: list[WorkflowPlan] = []
                for root in roots[:20]:
                    try:
                        items.append(await self._project(session, actor, root, role))
                    except WorkflowError as error:
                        if error.code not in {"WORKFLOW_NOT_FOUND", "WORKFLOW_ACCESS_DENIED"}:
                            raise
                return WorkflowPage(
                    items=tuple(items),
                    has_more=len(roots) > 20,
                    next_cursor=str(roots[19].id) if len(roots) > 20 else None,
                )
        except (SQLAlchemyError, TimeoutError):
            raise WorkflowError("WORKFLOW_STORAGE_UNAVAILABLE") from None
