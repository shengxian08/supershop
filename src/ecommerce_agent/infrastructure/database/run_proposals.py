"""Bounded keyset projection; authorize both the run and every proposal owner."""

from typing import Literal, cast
from uuid import UUID

from sqlalchemy import case, func, literal, select, tuple_, union_all
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.agent.models.interaction import WorkflowPlan
from ecommerce_agent.commerce.agent_workflows import WorkflowError
from ecommerce_agent.commerce.dispatch_proposals import dispatch_batch_request_id
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope
from ecommerce_agent.commerce.run_proposals import RunProposalPage, RunProposalReference
from ecommerce_agent.infrastructure.database.agent_task_models import AgentAfterSaleProposalRow
from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
from ecommerce_agent.infrastructure.database.cart_proposal_models import CartProposalRow
from ecommerce_agent.infrastructure.database.dispatch_proposal_models import DispatchProposalRow
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    CatalogMembershipRow,
    CatalogProposalRow,
    ImageProposalRow,
)
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.security.actor import ActorContext


class PostgresRunProposals:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(factory)
        self._workflows = PostgresWorkflowRepository(factory)

    async def _dispatch_scope(
        self, session: AsyncSession, who: PurchaseScope, run: AgentRunRow,
    ) -> tuple[UUID, tuple[UUID, ...]] | None:
        """A continuation reviews current per-order references from its owned root."""
        try:
            snapshot = WorkflowPlan.model_validate(run.workflow_plan)
        except ValueError:
            return None
        if snapshot.task_mode != "merchant_ops" or not any(
            step.kind == "dispatch" for step in snapshot.steps
        ):
            return None
        actor = ActorContext(who.tenant_id, who.customer_id, who.subject)
        try:
            root = await self._workflows._root(session, actor, snapshot.id)
            current = await self._workflows._project(session, actor, root, "catalog_manager")
        except WorkflowError:
            return snapshot.id, ()
        context = current.dispatch_context
        if context is None or context.tracking_mode != "synthetic_auto":
            return None
        references = {
            step.proposal.proposal_id: step for step in current.steps
            if step.kind == "dispatch" and step.proposal is not None
            and step.proposal.kind == "dispatch" and step.target is not None
            and step.target.kind == "order" and step.target.id in context.selected_order_ids
        }
        if len(references) > 8:
            return root.id, ()
        rows = await session.scalars(select(DispatchProposalRow).where(
            DispatchProposalRow.tenant_id == who.tenant_id,
            DispatchProposalRow.customer_id == who.customer_id,
            DispatchProposalRow.actor_subject == who.subject,
            DispatchProposalRow.source_run_id == root.id,
            DispatchProposalRow.id.in_(tuple(references)),
        ))
        verified = []
        for row in rows:
            step = references[row.id]
            if step.target is None or row.order_id != step.target.id:
                continue
            applied = step.status == "completed" and row.status == "applied"
            if applied or (
                row.client_request_id == dispatch_batch_request_id(
                    root.id, row.order_id, context.revision,
                ) and row.input_snapshot.get("carrier") == context.carrier
            ):
                verified.append(row.id)
        return root.id, tuple(verified)

    async def read(
        self, who: PurchaseScope, run_id: UUID, cursor: str | None = None
    ) -> RunProposalPage:
        anchor: tuple[str, UUID] | None = None
        if not isinstance(run_id, UUID):
            raise PurchaseError("INVALID_PURCHASE")
        if cursor is not None:
            try:
                kind, identifier = cursor.split(":")
                if (
                    kind not in {"catalog", "image", "dispatch", "cart", "aftersale"}
                    or str(UUID(identifier)) != identifier
                ):
                    raise ValueError
                anchor = kind, UUID(identifier)
            except (ValueError, AttributeError):
                raise PurchaseError("INVALID_PURCHASE") from None
        try:
            async with self._db._transaction() as session:
                await self._db._customer(session, who)
                owned = await session.scalar(
                    select(AgentRunRow)
                    .where(
                        AgentRunRow.tenant_id == who.tenant_id,
                        AgentRunRow.id == run_id,
                        AgentRunRow.customer_id == who.customer_id,
                        AgentRunRow.actor_subject == who.subject,
                    )
                    .with_for_update(read=True)
                )
                if owned is None:
                    raise PurchaseError("PURCHASE_NOT_FOUND")
                role = await session.scalar(
                    select(CatalogMembershipRow.role)
                    .where(
                        CatalogMembershipRow.tenant_id == who.tenant_id,
                        CatalogMembershipRow.customer_id == who.customer_id,
                        CatalogMembershipRow.actor_subject == who.subject,
                        CatalogMembershipRow.is_active.is_(True),
                    )
                    .with_for_update(read=True)
                )
                dispatch_scope = await self._dispatch_scope(session, who, owned) \
                    if role == "catalog_manager" else None
                statements = []
                for kind, row in (
                    ("cart", CartProposalRow),
                    ("aftersale", AgentAfterSaleProposalRow),
                    ("catalog", CatalogProposalRow),
                    ("image", ImageProposalRow),
                    ("dispatch", DispatchProposalRow),
                ):
                    if kind not in {"cart", "aftersale"} and role is None:
                        continue
                    if kind == "dispatch" and role != "catalog_manager":
                        continue
                    source = row.source_run_id == run_id
                    if kind == "dispatch" and dispatch_scope is not None:
                        source = (row.source_run_id == dispatch_scope[0]) & row.id.in_(
                            dispatch_scope[1]
                        )
                    statements.append(
                        select(
                            literal(kind).label("kind"),
                            row.id.label("proposal_id"),
                            case(
                                (
                                    (row.status == "pending")
                                    & (row.expires_at <= func.statement_timestamp()),
                                    "expired",
                                ),
                                else_=row.status,
                            ).label("status"),
                            row.created_at,
                            row.expires_at,
                        ).where(
                            row.tenant_id == who.tenant_id,
                            row.customer_id == who.customer_id,
                            row.actor_subject == who.subject,
                            source,
                        )
                    )
                refs = union_all(*statements).subquery()
                query = select(refs)
                if anchor is not None:
                    timestamp = await session.scalar(
                        select(refs.c.created_at).where(
                            refs.c.kind == anchor[0], refs.c.proposal_id == anchor[1]
                        )
                    )
                    if timestamp is None:
                        raise PurchaseError("PURCHASE_NOT_FOUND")
                    query = query.where(
                        tuple_(refs.c.created_at, refs.c.kind, refs.c.proposal_id)
                        > tuple_(literal(timestamp), literal(anchor[0]), literal(anchor[1]))
                    )
                rows = (
                    (
                        await session.execute(
                            query.order_by(
                                refs.c.created_at, refs.c.kind, refs.c.proposal_id
                            ).limit(21)
                        )
                    )
                    .mappings()
                    .all()
                )
                items = tuple(RunProposalReference.model_validate(dict(row)) for row in rows[:20])
                return RunProposalPage(
                    access_role=cast(Literal["catalog_editor", "catalog_manager"] | None, role),
                    run_id=run_id,
                    items=items,
                    has_more=len(rows) > 20,
                    next_cursor=f"{items[-1].kind}:{items[-1].proposal_id}"
                    if len(rows) > 20
                    else None,
                )
        except (SQLAlchemyError, OSError):
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE") from None
