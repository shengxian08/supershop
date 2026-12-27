"""Policy evidence and atomic proposal confirmation through the existing state machine."""

import hmac
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import AfterSaleInput
from ecommerce_agent.commerce.agent_aftersales import (
    AfterSaleContext,
    AfterSaleContextInput,
    AfterSaleProposal,
    PolicyEvidence,
    PolicyPublication,
    PolicyResults,
    PolicySearch,
    PrepareAfterSale,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow
from ecommerce_agent.infrastructure.database.agent_task_models import (
    AgentAfterSaleProposalRow,
    AgentPolicyRow,
)
from ecommerce_agent.infrastructure.database.models import AgentRunRow, OrderRow
from ecommerce_agent.infrastructure.database.purchasing import (
    PostgresPurchasingRepository,
    _digest,
    _safe,
)
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from ecommerce_agent.security.actor import ActorContext


def _policy(row: AgentPolicyRow) -> PolicyEvidence:
    return PolicyEvidence(
        id=row.id,
        policy_key=row.policy_key,
        version=row.version,
        title=row.title,
        source=row.source,
        text=row.text,
        effective_from=row.effective_from,
        effective_until=row.effective_until,
        published_at=row.published_at,
        published=row.published,
    )


class PolicyService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(sessions)

    @_safe
    async def publish(self, actor: ActorContext, input: PolicyPublication) -> PolicyEvidence:
        who = scope(actor)
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"policy:{who.tenant_id}:{input.policy_key}"},
            )
            previous = list(
                await session.scalars(
                    select(AgentPolicyRow)
                    .where(
                        AgentPolicyRow.tenant_id == who.tenant_id,
                        AgentPolicyRow.policy_key == input.policy_key,
                    )
                    .with_for_update()
                )
            )
            now = await self._db._clock(session)
            row = AgentPolicyRow(
                tenant_id=who.tenant_id,
                id=uuid4(),
                policy_key=input.policy_key,
                version=max((p.version for p in previous), default=0) + 1,
                title=input.title,
                source=input.source,
                text=input.text,
                effective_from=input.effective_from,
                effective_until=input.effective_until,
                published=True,
                published_at=now,
                publisher_subject=who.subject,
            )
            session.add(row)
            await session.flush()
            return _policy(row)

    @_safe
    async def search(self, actor: ActorContext, input: PolicySearch) -> PolicyResults:
        who = scope(actor)
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            now = await self._db._clock(session)
            active = (
                select(AgentPolicyRow.id)
                .where(
                    AgentPolicyRow.tenant_id == who.tenant_id,
                    AgentPolicyRow.published.is_(True),
                    AgentPolicyRow.effective_from <= now,
                    or_(
                        AgentPolicyRow.effective_until.is_(None),
                        AgentPolicyRow.effective_until > now,
                    ),
                )
                .distinct(AgentPolicyRow.policy_key)
                .order_by(AgentPolicyRow.policy_key, AgentPolicyRow.version.desc())
                .subquery()
            )
            query = select(AgentPolicyRow).where(
                AgentPolicyRow.id.in_(select(active.c.id)),
                AgentPolicyRow.tenant_id == who.tenant_id,
            )
            if input.policy_key:
                query = query.where(AgentPolicyRow.policy_key == input.policy_key)
            tokens = input.query.strip().split()[:8]
            patterns = [
                t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for t in tokens
            ]
            if patterns:
                query = query.where(
                    or_(
                        *(
                            field.ilike(f"%{token}%", escape="\\")
                            for token in patterns
                            for field in (
                                AgentPolicyRow.policy_key,
                                AgentPolicyRow.title,
                                AgentPolicyRow.text,
                            )
                        )
                    )
                )
            rows = await session.scalars(
                query.order_by(AgentPolicyRow.published_at.desc(), AgentPolicyRow.id).limit(
                    input.limit
                )
            )
            return PolicyResults(items=tuple(_policy(row) for row in rows), observed_at=now)

    @_safe
    async def get(self, actor: ActorContext, policy_id: UUID) -> PolicyEvidence:
        who = scope(actor)
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            row = await session.get(AgentPolicyRow, (who.tenant_id, policy_id))
            if row is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            return _policy(row)


def _proposal(row: AgentAfterSaleProposalRow) -> AfterSaleProposal:
    return AfterSaleProposal.model_validate(
        dict(
            proposal_id=row.id,
            client_request_id=row.client_request_id,
            input=row.input_snapshot,
            snapshot=row.order_snapshot,
            digest=row.digest,
            status=row.status,
            created_at=row.created_at,
            expires_at=row.expires_at,
            finished_at=row.finished_at,
            result=row.result_snapshot,
            requires_explicit_confirmation=row.status == "pending",
        )
    )


class AgentAfterSaleService:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], *, provider_key: str | None = None
    ) -> None:
        self._db = PostgresPurchasingRepository(sessions)
        self._aftersales = PostgresAfterSaleRepository(sessions)
        self._provider_key = provider_key

    def configure_provider(self, key: str | None) -> None:
        self._provider_key = key

    async def _current_policy(
        self, session: AsyncSession, who: PurchaseScope, policy_id: UUID, at: datetime
    ) -> None:
        policy = await session.get(AgentPolicyRow, (who.tenant_id, policy_id))
        if policy is None:
            raise PurchaseError("PURCHASE_CONFLICT")
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"policy:{who.tenant_id}:{policy.policy_key}"},
        )
        current = await session.scalar(
            select(AgentPolicyRow.id)
            .where(
                AgentPolicyRow.tenant_id == who.tenant_id,
                AgentPolicyRow.policy_key == policy.policy_key,
                AgentPolicyRow.published.is_(True),
                AgentPolicyRow.effective_from <= at,
                or_(AgentPolicyRow.effective_until.is_(None), AgentPolicyRow.effective_until > at),
            )
            .order_by(AgentPolicyRow.version.desc())
            .limit(1)
        )
        if current != policy_id:
            raise PurchaseError("PURCHASE_CONFLICT")

    async def _snapshot(
        self, session: AsyncSession, who: PurchaseScope, order_id: UUID
    ) -> AfterSaleContext:
        await self._aftersales._checkout(session, who, order_id, False)
        order = await session.get(OrderRow, (who.tenant_id, order_id), with_for_update=True)
        if order is None:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        if order.currency is None or order.total_amount_minor is None:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
        cases = await session.scalars(
            select(AfterSaleRow)
            .where(
                AfterSaleRow.tenant_id == who.tenant_id,
                AfterSaleRow.order_id == order_id,
                AfterSaleRow.customer_id == who.customer_id,
                AfterSaleRow.actor_subject == who.subject,
            )
            .order_by(AfterSaleRow.created_at.desc())
            .limit(20)
        )
        return AfterSaleContext(
            order_id=order_id,
            order_no=order.order_no,
            status=order.status,
            currency=order.currency,
            total_amount_minor=order.total_amount_minor,
            cases=tuple(
                {"case_id": str(c.id), "status": c.status, "version": c.version} for c in cases
            ),
            observed_at=await self._db._clock(session),
        )

    @_safe
    async def context(self, actor: ActorContext, input: AfterSaleContextInput) -> AfterSaleContext:
        who = scope(actor)
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            order_id = input.order_id
            if order_id is None:
                order_id = await session.scalar(
                    select(OrderRow.id)
                    .join(
                        CheckoutRow,
                        (
                            (CheckoutRow.tenant_id == OrderRow.tenant_id)
                            & (CheckoutRow.order_id == OrderRow.id)
                        ),
                    )
                    .where(
                        OrderRow.tenant_id == who.tenant_id,
                        OrderRow.order_no == input.order_no,
                        CheckoutRow.customer_id == who.customer_id,
                        CheckoutRow.actor_subject == who.subject,
                    )
                )
            if order_id is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            return await self._snapshot(session, who, order_id)

    async def _owned(
        self, session: AsyncSession, who: PurchaseScope, proposal_id: UUID
    ) -> AgentAfterSaleProposalRow:
        row = await session.get(
            AgentAfterSaleProposalRow, (who.tenant_id, proposal_id), with_for_update=True
        )
        if row is None or row.customer_id != who.customer_id or row.actor_subject != who.subject:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        if row.status == "pending" and row.expires_at <= await self._db._clock(session):
            row.status, row.finished_at = "expired", await self._db._clock(session)
        return row

    @_safe
    async def prepare(
        self,
        actor: ActorContext,
        input: PrepareAfterSale,
        request_id: UUID,
        trace_id: UUID,
        *,
        source_run_id: UUID | None = None,
    ) -> AfterSaleProposal:
        who = scope(actor)
        normalized = PrepareAfterSale.model_validate(input.model_dump())
        AfterSaleInput(client_request_id=request_id, reason=normalized.reason)
        fingerprint = _digest(
            [normalized.model_dump(mode="json"), str(source_run_id) if source_run_id else None]
        )
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            previous = await session.scalar(
                select(AgentAfterSaleProposalRow)
                .where(
                    AgentAfterSaleProposalRow.tenant_id == who.tenant_id,
                    AgentAfterSaleProposalRow.customer_id == who.customer_id,
                    AgentAfterSaleProposalRow.actor_subject == who.subject,
                    AgentAfterSaleProposalRow.client_request_id == request_id,
                )
                .with_for_update()
            )
            if previous:
                if previous.fingerprint != fingerprint:
                    raise PurchaseError("PURCHASE_CONFLICT")
                return _proposal(await self._owned(session, who, previous.id))
            if source_run_id is not None and not await session.scalar(
                select(AgentRunRow.id).where(
                    AgentRunRow.tenant_id == who.tenant_id,
                    AgentRunRow.id == source_run_id,
                    AgentRunRow.customer_id == who.customer_id,
                    AgentRunRow.actor_subject == who.subject,
                    AgentRunRow.status == "running",
                    AgentRunRow.cancel_requested.is_(False),
                )
            ):
                raise PurchaseError("PURCHASE_FORBIDDEN")
            count = await session.scalar(
                select(func.count())
                .select_from(AgentAfterSaleProposalRow)
                .where(
                    AgentAfterSaleProposalRow.tenant_id == who.tenant_id,
                    AgentAfterSaleProposalRow.customer_id == who.customer_id,
                    AgentAfterSaleProposalRow.actor_subject == who.subject,
                    AgentAfterSaleProposalRow.status == "pending",
                )
            )
            if count is not None and count >= 100:
                raise PurchaseError("PURCHASE_CAPACITY")
            snapshot = await self._snapshot(session, who, normalized.order_id)
            if snapshot.status not in {"paid", "processing", "shipped", "delivered"} or any(
                c["status"] not in {"withdrawn", "rejected"} for c in snapshot.cases
            ):
                raise PurchaseError("ORDER_STATE_CONFLICT")
            for policy_id in sorted(normalized.policy_ids):
                await self._current_policy(session, who, policy_id, snapshot.observed_at)
            now = await self._db._clock(session)
            digest = _digest(
                [1, normalized.model_dump(mode="json"), snapshot.model_dump(mode="json")]
            )
            row = AgentAfterSaleProposalRow(
                tenant_id=who.tenant_id,
                id=uuid4(),
                customer_id=who.customer_id,
                actor_subject=who.subject,
                client_request_id=request_id,
                order_id=normalized.order_id,
                source_run_id=source_run_id,
                fingerprint=fingerprint,
                digest=digest,
                input_snapshot=normalized.model_dump(mode="json"),
                order_snapshot=snapshot.model_dump(mode="json"),
                status="pending",
                created_at=now,
                expires_at=now + timedelta(minutes=30),
            )
            session.add(row)
            await session.flush()
            return _proposal(row)

    @_safe
    async def get(self, actor: ActorContext, proposal_id: UUID) -> AfterSaleProposal:
        who = scope(actor)
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            return _proposal(await self._owned(session, who, proposal_id))

    @_safe
    async def confirm(
        self,
        actor: ActorContext,
        proposal_id: UUID,
        digest: str,
        expected_version: int,
        trace_id: UUID,
    ) -> AfterSaleProposal:
        who = scope(actor)
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            row = await self._owned(session, who, proposal_id)
            if expected_version != 1 or not hmac.compare_digest(digest, row.digest):
                raise PurchaseError("PURCHASE_CONFLICT")
            if row.status == "confirmed":
                return _proposal(row)
            if row.status != "pending":
                raise PurchaseError("ORDER_STATE_CONFLICT")
            snapshot = await self._snapshot(session, who, row.order_id)
            keys = ("order_no", "status", "currency", "total_amount_minor", "cases")
            current = snapshot.model_dump(mode="json")
            if any(current[key] != row.order_snapshot[key] for key in keys):
                raise PurchaseError("PURCHASE_CONFLICT")
            input = PrepareAfterSale.model_validate(row.input_snapshot)
            for policy_id in sorted(input.policy_ids):
                await self._current_policy(session, who, policy_id, snapshot.observed_at)
            action_id = uuid5(NAMESPACE_URL, f"aftersale-proposal:{row.id}:{row.digest}")
            receipt = await self._aftersales.create_in_session(
                session,
                who,
                row.order_id,
                AfterSaleInput(client_request_id=action_id, reason=input.reason),
                trace_id,
                self._provider_key,
            )
            row.status, row.finished_at = "confirmed", await self._db._clock(session)
            row.result_snapshot = receipt.model_dump(mode="json")
            await session.flush()
            return _proposal(row)

    @_safe
    async def reject(self, actor: ActorContext, proposal_id: UUID) -> AfterSaleProposal:
        who = scope(actor)
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            row = await self._owned(session, who, proposal_id)
            if row.status == "pending":
                row.status, row.finished_at = "rejected", await self._db._clock(session)
            elif row.status != "rejected":
                raise PurchaseError("ORDER_STATE_CONFLICT")
            return _proposal(row)
