"""Review snapshots and fulfillment commit together under the original order locks."""

import hmac
import json
import re
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.dispatch_proposals import (
    DispatchProposal,
    DispatchProposalInput,
    DispatchProposalOrder,
)
from ecommerce_agent.commerce.fulfillment import DispatchInput
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope
from ecommerce_agent.infrastructure.database.dispatch_proposal_models import DispatchProposalRow
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import _digest, _safe
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow


def _bounded(*snapshots: object) -> None:
    # Default separators match JSONB text spacing; UTF-8 counts actual bytes, not characters.
    if (
        sum(
            len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
            for value in snapshots
            if value is not None
        )
        > 65536
    ):
        raise PurchaseError("PURCHASE_CAPACITY")


def _view(row: DispatchProposalRow) -> DispatchProposal:
    return DispatchProposal.model_validate(
        dict(
            proposal_id=row.id,
            client_request_id=row.client_request_id,
            digest=row.digest,
            input={k: v for k, v in row.input_snapshot.items() if k != "_synthetic_revision"},
            order=row.order_snapshot,
            status=row.status,
            created_at=row.created_at,
            expires_at=row.expires_at,
            finished_at=row.finished_at,
            result=row.result_snapshot,
        )
    )


def _order_fingerprint(checkout: CheckoutRow, order: OrderRow, payment: PaymentRow) -> str:
    return _digest(
        {
            "checkout": {
                "tenant_id": str(checkout.tenant_id),
                "order_id": str(checkout.order_id),
                "customer_id": str(checkout.customer_id),
                "subject": checkout.actor_subject,
                "shipping": checkout.shipping,
                "items": checkout.items,
                "created_at": checkout.created_at.isoformat(),
                "reservation_status": checkout.reservation_status,
            },
            "order": {
                "id": str(order.id),
                "customer_id": str(order.customer_id),
                "order_no": order.order_no,
                "status": order.status,
                "currency": order.currency,
                "amount": order.total_amount_minor,
                "created_at": order.created_at.isoformat(),
            },
            "payment": {
                "id": str(payment.id),
                "customer_id": str(payment.customer_id),
                "subject": payment.actor_subject,
                "provider": payment.provider_key,
                "transaction_id": payment.transaction_id,
                "state": payment.state,
                "amount": payment.amount_minor,
                "currency": payment.currency,
            },
        }
    )


class PostgresDispatchProposalRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._fulfillment = PostgresFulfillmentRepository(factory)
        self._db = self._fulfillment._db

    @_safe
    async def preflight(self, who: PurchaseScope, proposal_ids: tuple[UUID, ...]) -> None:
        """Authorize the entire batch without expiring or otherwise changing any row."""
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            rows = (
                await session.scalars(
                    select(DispatchProposalRow).where(
                        DispatchProposalRow.tenant_id == who.tenant_id,
                        DispatchProposalRow.customer_id == who.customer_id,
                        DispatchProposalRow.actor_subject == who.subject,
                        DispatchProposalRow.id.in_(proposal_ids),
                    )
                )
            ).all()
            if len(rows) != len(proposal_ids):
                raise PurchaseError("PURCHASE_NOT_FOUND")

    @_safe
    async def preflight_orders(self, who: PurchaseScope, order_ids: tuple[UUID, ...]) -> None:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            ids = (
                await session.scalars(
                    select(CheckoutRow.order_id).where(
                        CheckoutRow.tenant_id == who.tenant_id,
                        CheckoutRow.order_id.in_(order_ids),
                    )
                )
            ).all()
            if len(ids) != len(order_ids):
                raise PurchaseError("PURCHASE_NOT_FOUND")

    async def propose_synthetic(
        self,
        who: PurchaseScope,
        request_id: UUID,
        trace_id: UUID,
        *,
        order_id: UUID,
        carrier: str,
        revision: int,
        source_run_id: UUID,
    ) -> DispatchProposal:
        from ecommerce_agent.commerce.dispatch_proposals import (
            DispatchBatchInput,
            dispatch_batch_request_id,
        )

        validated = DispatchBatchInput(order_ids=(order_id,), carrier=carrier, revision=revision)
        if request_id != dispatch_batch_request_id(source_run_id, order_id, revision):
            raise PurchaseError("INVALID_PURCHASE")
        return await self._propose(
            who,
            request_id,
            trace_id,
            DispatchProposalInput(
                order_id=order_id, carrier=validated.carrier, tracking_number="SYNTH"
            ),
            source_run_id=source_run_id,
            synthetic_revision=revision,
        )

    async def _expire(self, session: AsyncSession, row: DispatchProposalRow) -> None:
        now = await self._db._clock(session)
        if row.status == "pending" and row.expires_at <= now:
            row.status, row.finished_at = "expired", now

    async def _owned(
        self, session: AsyncSession, who: PurchaseScope, proposal_id: UUID
    ) -> DispatchProposalRow:
        await self._db._merchant(session, who, manager=True)
        row = await session.get(
            DispatchProposalRow, (who.tenant_id, proposal_id), with_for_update=True
        )
        if row is None or row.customer_id != who.customer_id or row.actor_subject != who.subject:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        await self._expire(session, row)
        return row

    @_safe
    async def propose(
        self,
        who: PurchaseScope,
        request_id: UUID,
        trace_id: UUID,
        input: DispatchProposalInput,
        *,
        source_run_id: UUID | None = None,
    ) -> DispatchProposal:
        return await self._propose(who, request_id, trace_id, input, source_run_id=source_run_id)

    @_safe
    async def _propose(
        self,
        who: PurchaseScope,
        request_id: UUID,
        trace_id: UUID,
        input: DispatchProposalInput,
        *,
        source_run_id: UUID | None = None,
        synthetic_revision: int | None = None,
    ) -> DispatchProposal:
        if (
            not isinstance(request_id, UUID)
            or not isinstance(trace_id, UUID)
            or (source_run_id is not None and not isinstance(source_run_id, UUID))
        ):
            raise PurchaseError("INVALID_PURCHASE")
        input = DispatchProposalInput.model_validate(input.model_dump())
        snapshot = input.model_dump(mode="json")
        if synthetic_revision is not None:
            snapshot["_synthetic_revision"] = synthetic_revision
        fingerprint = _digest(snapshot)
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"dispatch-proposals:{who.tenant_id}"},
            )
            old = await session.scalar(
                select(DispatchProposalRow)
                .where(
                    DispatchProposalRow.tenant_id == who.tenant_id,
                    DispatchProposalRow.customer_id == who.customer_id,
                    DispatchProposalRow.actor_subject == who.subject,
                    DispatchProposalRow.client_request_id == request_id,
                )
                .with_for_update()
            )
            if old is not None:
                if old.request_fingerprint != fingerprint or old.source_run_id != source_run_id:
                    raise PurchaseError("PURCHASE_CONFLICT")
                await self._expire(session, old)
                return _view(old)
            # Revision metadata stays private in the existing snapshot. The tenant
            # admission lock serializes both retries and concurrent amendments.
            superseded = []
            if synthetic_revision is not None:
                siblings = (
                    await session.scalars(
                        select(DispatchProposalRow)
                        .where(
                            DispatchProposalRow.tenant_id == who.tenant_id,
                            DispatchProposalRow.customer_id == who.customer_id,
                            DispatchProposalRow.actor_subject == who.subject,
                            DispatchProposalRow.source_run_id == source_run_id,
                            DispatchProposalRow.order_id == input.order_id,
                        )
                        .with_for_update()
                    )
                ).all()
                for sibling in siblings:
                    # Legacy manual proposals in this same workflow precede the
                    # first synthetic revision and must leave the review queue.
                    revision = sibling.input_snapshot.get("_synthetic_revision", 0)
                    if isinstance(revision, int):
                        if revision >= synthetic_revision:
                            raise PurchaseError("PURCHASE_CONFLICT")
                        if sibling.status == "pending":
                            superseded.append(sibling)
            now = await self._db._clock(session)
            total, active = (
                await session.execute(
                    select(
                        func.count(),
                        func.count().filter(
                            DispatchProposalRow.status == "pending",
                            DispatchProposalRow.expires_at > now,
                        ),
                    ).where(DispatchProposalRow.tenant_id == who.tenant_id)
                )
            ).one()
            if total >= 10000 or active - sum(s.expires_at > now for s in superseded) >= 20:
                raise PurchaseError("PURCHASE_CAPACITY")
            checkout = await self._fulfillment._checkout(session, who, input.order_id)
            _, order, payment = await self._fulfillment.lock_dispatch(session, who, checkout)
            for sibling in superseded:
                sibling.status, sibling.finished_at = "stale", now
            order_snapshot = DispatchProposalOrder.model_validate(
                dict(
                    order_id=order.id,
                    order_no=order.order_no,
                    status=order.status,
                    currency=order.currency,
                    total_amount_minor=order.total_amount_minor,
                    items=checkout.items,
                    created_at=order.created_at,
                )
            ).model_dump(mode="json")
            now = await self._db._clock(session)
            proposal_id, expires = uuid4(), now + timedelta(minutes=15)
            if synthetic_revision is not None:
                snapshot["tracking_number"] = "SYNTH-" + proposal_id.hex.upper()
            _bounded(snapshot, order_snapshot)
            row = DispatchProposalRow(
                tenant_id=who.tenant_id,
                id=proposal_id,
                customer_id=who.customer_id,
                actor_subject=who.subject,
                order_id=order.id,
                client_request_id=request_id,
                execution_request_id=uuid4(),
                trace_id=trace_id,
                source_run_id=source_run_id,
                request_fingerprint=fingerprint,
                order_fingerprint=_order_fingerprint(checkout, order, payment),
                digest=_digest(
                    {
                        "version": 1,
                        "id": str(proposal_id),
                        "input": snapshot,
                        "order": order_snapshot,
                        "expires_at": expires.isoformat(),
                    }
                ),
                input_snapshot=snapshot,
                order_snapshot=order_snapshot,
                status="pending",
                created_at=now,
                expires_at=expires,
            )
            session.add(row)
            await session.flush()
            return _view(row)

    @_safe
    async def get(self, who: PurchaseScope, proposal_id: UUID) -> DispatchProposal:
        async with self._db._transaction() as session:
            return _view(await self._owned(session, who, proposal_id))

    @_safe
    async def list(self, who: PurchaseScope) -> tuple[DispatchProposal, ...]:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            rows = (
                await session.scalars(
                    select(DispatchProposalRow)
                    .where(
                        DispatchProposalRow.tenant_id == who.tenant_id,
                        DispatchProposalRow.customer_id == who.customer_id,
                        DispatchProposalRow.actor_subject == who.subject,
                    )
                    .order_by(DispatchProposalRow.created_at.desc(), DispatchProposalRow.id.desc())
                    .limit(20)
                    .with_for_update()
                )
            ).all()
            for row in rows:
                await self._expire(session, row)
            return tuple(_view(row) for row in rows)

    @_safe
    async def reject(self, who: PurchaseScope, proposal_id: UUID) -> DispatchProposal:
        async with self._db._transaction() as session:
            row = await self._owned(session, who, proposal_id)
            if row.status == "pending":
                row.status, row.finished_at = "rejected", await self._db._clock(session)
            return _view(row)

    @_safe
    async def confirm(self, who: PurchaseScope, proposal_id: UUID, digest: str) -> DispatchProposal:
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise PurchaseError("INVALID_PURCHASE")
        async with self._db._transaction() as session:
            # Same owner-first order as direct fulfillment prevents replay/dispatch deadlocks.
            await self._db._owner_lock(session, who)
            row = await self._owned(session, who, proposal_id)
            if not hmac.compare_digest(row.digest, digest):
                raise PurchaseError("PURCHASE_CONFLICT")
            if row.status != "pending":
                return _view(row)
            input = _view(row).input
            stale = False
            try:
                checkout = await self._fulfillment._checkout(session, who, input.order_id)
                _, order, payment = await self._fulfillment.lock_dispatch(session, who, checkout)
                stale = _order_fingerprint(checkout, order, payment) != row.order_fingerprint
            except PurchaseError as error:
                if error.code not in {"PURCHASE_NOT_FOUND", "ORDER_STATE_CONFLICT"}:
                    raise
                stale = True
            # Time is checked after every potentially contended checkout/payment/order lock.
            await self._expire(session, row)
            if row.status == "expired":
                return _view(row)
            if stale:
                row.status, row.finished_at = "stale", await self._db._clock(session)
            else:
                result = await self._fulfillment.dispatch_locked(
                    session,
                    who,
                    checkout,
                    order,
                    DispatchInput(
                        client_request_id=row.execution_request_id,
                        carrier=input.carrier,
                        tracking_number=input.tracking_number,
                    ),
                    row.trace_id,
                )
                snapshot = result.model_dump(mode="json")
                _bounded(row.input_snapshot, row.order_snapshot, snapshot)
                row.status, row.result_snapshot = "applied", snapshot
                row.finished_at = await self._db._clock(session)
            await session.flush()
            return _view(row)
