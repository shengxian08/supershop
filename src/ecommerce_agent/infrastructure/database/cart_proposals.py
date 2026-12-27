"""Customer confirmation and the original cart command commit in one transaction."""

import hmac
import re
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from ecommerce_agent.commerce.cart_proposals import (
    CartProposal,
    CartProposalInput,
    CartProposalProduct,
    CartProposalResult,
    CartProposalSnapshot,
    ClearExpiredCartProposalsResult,
    ExpiredCartProposalSummary,
)
from ecommerce_agent.commerce.purchasing import CartChange, PurchaseError, PurchaseScope
from ecommerce_agent.execution.trace import traced
from ecommerce_agent.infrastructure.database.cart_proposal_models import CartProposalRow
from ecommerce_agent.infrastructure.database.models import AgentRunRow
from ecommerce_agent.infrastructure.database.purchasing import (
    PostgresPurchasingRepository,
    _digest,
    _safe,
)
from ecommerce_agent.infrastructure.database.purchasing_models import (
    InventoryRow,
    PurchaseCartItemRow,
    PurchaseCartRow,
)


def _view(row: CartProposalRow) -> CartProposal:
    return CartProposal.model_validate(dict(
        proposal_id=row.id, client_request_id=row.client_request_id, digest=row.digest,
        input=row.input_snapshot, snapshot=row.snapshot, status=row.status,
        created_at=row.created_at, expires_at=row.expires_at, finished_at=row.finished_at,
        result=row.result_snapshot,
    ))


def _expired_at(cutoff: datetime) -> ColumnElement[bool]:
    # Also recognize explicitly expired receipts as of the preview, without
    # sweeping proposals that become expired only after its fixed cutoff.
    return and_(CartProposalRow.status.in_(("pending", "expired")), or_(
        CartProposalRow.expires_at <= cutoff,
        and_(CartProposalRow.status == "expired", CartProposalRow.finished_at <= cutoff),
    ))


class PostgresCartProposalRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(factory)

    async def _expire(self, session: AsyncSession, row: CartProposalRow) -> None:
        now = await self._db._clock(session)
        if row.status == "pending" and row.expires_at <= now:
            row.status, row.finished_at = "expired", now

    async def _owned(
        self, session: AsyncSession, who: PurchaseScope, proposal_id: UUID,
    ) -> CartProposalRow:
        row = await session.scalar(select(CartProposalRow).where(
            CartProposalRow.tenant_id == who.tenant_id, CartProposalRow.id == proposal_id,
            CartProposalRow.customer_id == who.customer_id,
            CartProposalRow.actor_subject == who.subject,
        ).with_for_update())
        if row is None:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        await self._expire(session, row)
        return row

    async def _snapshot(
        self, session: AsyncSession, who: PurchaseScope, input: CartProposalInput,
    ) -> CartProposalSnapshot:
        key = (who.tenant_id, who.customer_id, who.subject)
        cart = await session.get(PurchaseCartRow, key)
        line = await session.get(PurchaseCartItemRow, (*key, input.product_id))
        if not input.quantity and line is None:
            raise PurchaseError("INVALID_PURCHASE")
        product = await self._db._product(session, who, input.product_id, buy=bool(input.quantity))
        inventory = await session.get(InventoryRow, (who.tenant_id, input.product_id))
        return CartProposalSnapshot(
            product=CartProposalProduct(
                product_id=product.id, sku=product.sku, name=product.name,
                unit_price_minor=product.price_minor, currency=product.currency,
                purchasable=product.is_active and product.archived_at is None,
            ),
            cart_version=cart.version if cart else 0,
            before_quantity=line.quantity if line else 0,
            available_quantity=max(0, inventory.on_hand - inventory.reserved) if inventory else 0,
        )

    @_safe
    @traced("db", "事务保存购物车待确认提案", inputs=("input",))
    async def propose(
        self, who: PurchaseScope, request_id: UUID, trace_id: UUID, input: CartProposalInput,
        *, source_run_id: UUID | None = None,
    ) -> CartProposal:
        if not isinstance(request_id, UUID) or not isinstance(trace_id, UUID):
            raise PurchaseError("INVALID_PURCHASE")
        input = CartProposalInput.model_validate(input.model_dump())
        content = input.model_dump(mode="json")
        fingerprint = _digest(content)
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            old = await session.scalar(select(CartProposalRow).where(
                CartProposalRow.tenant_id == who.tenant_id,
                CartProposalRow.customer_id == who.customer_id,
                CartProposalRow.actor_subject == who.subject,
                CartProposalRow.client_request_id == request_id,
            ).with_for_update())
            if old is not None:
                if old.request_fingerprint != fingerprint or old.source_run_id != source_run_id:
                    raise PurchaseError("PURCHASE_CONFLICT")
                await self._expire(session, old)
                return _view(old)
            if source_run_id is not None and (
                not isinstance(source_run_id, UUID) or not await session.scalar(select(
                    AgentRunRow.id,
                ).where(
                    AgentRunRow.tenant_id == who.tenant_id, AgentRunRow.id == source_run_id,
                    AgentRunRow.customer_id == who.customer_id,
                    AgentRunRow.actor_subject == who.subject,
                ))
            ):
                raise PurchaseError("PURCHASE_NOT_FOUND")
            now = await self._db._clock(session)
            total, active = (await session.execute(select(
                func.count(), func.count().filter(
                    CartProposalRow.status == "pending", CartProposalRow.expires_at > now,
                ),
            ).where(
                CartProposalRow.tenant_id == who.tenant_id,
                CartProposalRow.customer_id == who.customer_id,
                CartProposalRow.actor_subject == who.subject,
            ))).one()
            if total >= 10000 or active >= 20:
                raise PurchaseError("PURCHASE_CAPACITY")
            snapshot = await self._snapshot(session, who, input)
            if snapshot.before_quantity == input.quantity:
                raise PurchaseError("INVALID_PURCHASE")
            if (
                input.quantity and not snapshot.before_quantity
                and len(await self._db._cart_items(session, who)) >= 50
            ):
                raise PurchaseError("PURCHASE_CAPACITY")
            now = await self._db._clock(session)
            proposal_id, expires = uuid4(), now + timedelta(minutes=15)
            row = CartProposalRow(
                tenant_id=who.tenant_id, id=proposal_id, customer_id=who.customer_id,
                actor_subject=who.subject, product_id=input.product_id,
                client_request_id=request_id, execution_request_id=uuid4(), trace_id=trace_id,
                source_run_id=source_run_id, request_fingerprint=fingerprint,
                product_fingerprint=_digest(snapshot.product.model_dump(mode="json")),
                digest=_digest({"id": str(proposal_id), "input": content,
                                "snapshot": snapshot.model_dump(mode="json"),
                                "expires_at": expires.isoformat()}),
                input_snapshot=content, snapshot=snapshot.model_dump(mode="json"),
                status="pending", created_at=now, expires_at=expires,
            )
            session.add(row)
            await session.flush()
            return _view(row)

    @_safe
    async def get(self, who: PurchaseScope, proposal_id: UUID) -> CartProposal:
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            return _view(await self._owned(session, who, proposal_id))

    @_safe
    async def list(self, who: PurchaseScope) -> tuple[CartProposal, ...]:
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            rows = (await session.scalars(select(CartProposalRow).where(
                CartProposalRow.tenant_id == who.tenant_id,
                CartProposalRow.customer_id == who.customer_id,
                CartProposalRow.actor_subject == who.subject,
                CartProposalRow.status != "rejected",
            ).order_by(CartProposalRow.created_at.desc(), CartProposalRow.id.desc())
                .limit(20).with_for_update())).all()
            for row in rows:
                await self._expire(session, row)
            return tuple(_view(row) for row in rows)

    @_safe
    async def expired_summary(self, who: PurchaseScope) -> ExpiredCartProposalSummary:
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            now = await self._db._clock(session)
            count = await session.scalar(select(func.count()).select_from(CartProposalRow).where(
                CartProposalRow.tenant_id == who.tenant_id,
                CartProposalRow.customer_id == who.customer_id,
                CartProposalRow.actor_subject == who.subject,
                _expired_at(now),
            ))
            assert count is not None
            return ExpiredCartProposalSummary(expired_count=count, cutoff=now)

    @_safe
    async def clear_expired(
        self, who: PurchaseScope, expired_before: datetime | None = None,
    ) -> ClearExpiredCartProposalsResult:
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            now = await self._db._clock(session)
            cutoff = expired_before or now
            if cutoff.tzinfo is None or cutoff > now:
                raise PurchaseError("INVALID_PURCHASE")
            # Match expiry in the database, across all history. Retain immutable
            # receipts; never use the ordinary reject operation for a bulk clear.
            cleared = update(CartProposalRow).where(
                CartProposalRow.tenant_id == who.tenant_id,
                CartProposalRow.customer_id == who.customer_id,
                CartProposalRow.actor_subject == who.subject,
                _expired_at(cutoff),
            ).values(status="rejected", finished_at=now).returning(CartProposalRow.id).cte()
            count = await session.scalar(select(func.count()).select_from(cleared))
            assert count is not None
            return ClearExpiredCartProposalsResult(cleared_count=count)

    @_safe
    async def reject(self, who: PurchaseScope, proposal_id: UUID) -> CartProposal:
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            row = await self._owned(session, who, proposal_id)
            # Retain a non-executable receipt for original-request replay and
            # workflow references. Discarding never reverses an applied change.
            if row.status in {"pending", "expired", "stale"}:
                row.status, row.finished_at = "rejected", await self._db._clock(session)
            return _view(row)

    @_safe
    async def confirm(self, who: PurchaseScope, proposal_id: UUID, digest: str) -> CartProposal:
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise PurchaseError("INVALID_PURCHASE")
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            row = await self._owned(session, who, proposal_id)
            if not hmac.compare_digest(row.digest, digest):
                raise PurchaseError("PURCHASE_CONFLICT")
            if row.status != "pending":
                return _view(row)
            input = CartProposalInput.model_validate(row.input_snapshot)
            original = CartProposalSnapshot.model_validate(row.snapshot)
            stale = False
            try:
                current = await self._snapshot(session, who, input)
                stale = (current.cart_version != original.cart_version
                         or current.before_quantity != original.before_quantity
                         or _digest(current.product.model_dump(mode="json"))
                         != row.product_fingerprint)
            except PurchaseError as error:
                if error.code not in {
                    "PURCHASE_NOT_FOUND", "PRODUCT_UNAVAILABLE", "INVALID_PURCHASE",
                }:
                    raise
                stale = True
            # Product locks may wait: expiry must be checked after obtaining them.
            await self._expire(session, row)
            if row.status == "expired":
                return _view(row)
            if stale:
                row.status, row.finished_at = "stale", await self._db._clock(session)
            else:
                result = await self._db.change_cart_locked(session, who, CartChange(
                    client_request_id=row.execution_request_id,
                    expected_version=original.cart_version,
                    product_id=input.product_id, quantity=input.quantity,
                ))
                row.result_snapshot = CartProposalResult(
                    product_id=input.product_id, quantity=input.quantity,
                    cart_version=result.version,
                ).model_dump(mode="json")
                row.status, row.finished_at = "applied", await self._db._clock(session)
            await session.flush()
            return _view(row)
