"""Only explicit confirmation can execute the immutable proposed catalog command."""

import hashlib
import hmac
import json
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.proposals import (
    CatalogProposal,
    CatalogProposalInput,
    ProposalContent,
    ProposalError,
)
from ecommerce_agent.infrastructure.database.models import (
    CatalogProposalRow,
    ProductDraftRow,
    ProductRow,
)
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import (
    SqlAlchemyCatalogManagementRepository,
    _safe_storage_errors,
    _snapshot,
    _view,
)
from ecommerce_agent.modules.catalog.management import CatalogManagementError, CatalogScope


def _proposal(row: CatalogProposalRow) -> CatalogProposal:
    published = dict(row.published_snapshot) if row.published_snapshot is not None else None
    if published is not None:
        published.setdefault("category", "other")
    return CatalogProposal.model_validate(
        {
            "proposal_id": row.id,
            "client_request_id": row.client_request_id,
            "digest": row.digest,
            "input": row.input_snapshot,
            "before": row.before_snapshot,
            "published_before": published,
            "status": row.status,
            "created_at": row.created_at,
            "expires_at": row.expires_at,
            "finished_at": row.finished_at,
            "result": row.result_snapshot,
        }
    )


class PostgresCatalogProposalRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._catalog = SqlAlchemyCatalogManagementRepository(factory)

    async def _clock(self, session: AsyncSession) -> datetime:
        return cast(datetime, await session.scalar(select(func.clock_timestamp())))

    async def _owned(
        self, session: AsyncSession, scope: CatalogScope, proposal_id: UUID
    ) -> CatalogProposalRow:
        await self._catalog._authorize(session, scope)
        row = await session.get(
            CatalogProposalRow, (scope.tenant_id, proposal_id), with_for_update=True
        )
        if (
            row is None
            or row.customer_id != scope.customer_id
            or row.actor_subject != scope.actor_subject
        ):
            raise ProposalError("PROPOSAL_NOT_FOUND")
        now = await self._clock(session)
        if row.status == "pending" and row.expires_at <= now:
            row.status, row.finished_at = "expired", now
        return row

    @_safe_storage_errors
    async def propose(
        self,
        scope: CatalogScope,
        request_id: UUID,
        trace_id: UUID,
        input: CatalogProposalInput,
        *,
        source_run_id: UUID | None = None,
    ) -> CatalogProposal:
        if (
            not isinstance(request_id, UUID)
            or not isinstance(trace_id, UUID)
            or (source_run_id is not None and not isinstance(source_run_id, UUID))
        ):
            raise ProposalError("INVALID_PROPOSAL")
        input = CatalogProposalInput.model_validate(input.model_dump())
        fingerprint = input.fingerprint()
        async with self._catalog._transaction() as session:
            await self._catalog._authorize(
                session, scope, manager=input.operation in {"publish", "unpublish", "archive"}
            )
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"catalog-proposals:{scope.tenant_id}"},
            )
            old = await session.scalar(
                select(CatalogProposalRow)
                .where(
                    CatalogProposalRow.tenant_id == scope.tenant_id,
                    CatalogProposalRow.customer_id == scope.customer_id,
                    CatalogProposalRow.actor_subject == scope.actor_subject,
                    CatalogProposalRow.client_request_id == request_id,
                )
                .with_for_update()
            )
            now = await self._clock(session)
            if old is not None:
                if old.request_fingerprint != fingerprint or old.source_run_id != source_run_id:
                    raise ProposalError("PROPOSAL_REQUEST_CONFLICT")
                if old.status == "pending" and old.expires_at <= now:
                    old.status, old.finished_at = "expired", now
                return _proposal(old)
            count = await session.scalar(
                select(func.count())
                .select_from(CatalogProposalRow)
                .where(CatalogProposalRow.tenant_id == scope.tenant_id)
            )
            active = await session.scalar(
                select(func.count())
                .select_from(CatalogProposalRow)
                .where(
                    CatalogProposalRow.tenant_id == scope.tenant_id,
                    CatalogProposalRow.status == "pending",
                    CatalogProposalRow.expires_at > now,
                )
            )
            if (count or 0) >= 10000 or (active or 0) >= 20:
                raise ProposalError("PROPOSAL_CAPACITY_EXCEEDED")
            before = None
            published = None
            if input.product_id is not None:
                product = await session.get(
                    ProductRow, (scope.tenant_id, input.product_id), with_for_update={"read": True}
                )
                if product is None:
                    raise CatalogManagementError("PRODUCT_NOT_FOUND")
                if product.version != input.expected_version:
                    raise CatalogManagementError("PRODUCT_VERSION_CONFLICT")
                draft = await session.get(ProductDraftRow, (scope.tenant_id, input.product_id))
                before = _snapshot(_view(product, draft))
                if product.is_active and product.archived_at is None:
                    published = ProposalContent.model_validate(
                        {
                            "name": product.name,
                            "description": product.description,
                            "price_minor": product.price_minor,
                            "currency": product.currency,
                            "category": product.category,
                            "images": product.images,
                        }
                    ).model_dump(mode="json")
            if input.content is not None:
                await self._catalog._validate_images(
                    session, scope, input.content.business().images or ()
                )
            proposal_id, expires = uuid4(), now + timedelta(minutes=15)
            snapshot = input.snapshot()
            digest_data = {
                "version": 1,
                "id": str(proposal_id),
                "input": snapshot,
                "before": before,
                "published_before": published,
                "expires_at": expires.isoformat(),
            }
            digest = hashlib.sha256(
                json.dumps(
                    digest_data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest()
            row = CatalogProposalRow(
                tenant_id=scope.tenant_id,
                id=proposal_id,
                customer_id=scope.customer_id,
                actor_subject=scope.actor_subject,
                client_request_id=request_id,
                execution_request_id=uuid4(),
                trace_id=trace_id,
                source_run_id=source_run_id,
                request_fingerprint=fingerprint,
                digest=digest,
                input_snapshot=snapshot,
                before_snapshot=before,
                published_snapshot=published,
                result_snapshot=None,
                status="pending",
                created_at=now,
                expires_at=expires,
                finished_at=None,
            )
            session.add(row)
            await session.flush()
            return _proposal(row)

    @_safe_storage_errors
    async def get(self, scope: CatalogScope, proposal_id: UUID) -> CatalogProposal:
        async with self._catalog._transaction() as session:
            return _proposal(await self._owned(session, scope, proposal_id))

    @_safe_storage_errors
    async def list(self, scope: CatalogScope) -> tuple[CatalogProposal, ...]:
        async with self._catalog._transaction() as session:
            await self._catalog._authorize(session, scope)
            rows = (
                await session.scalars(
                    select(CatalogProposalRow)
                    .where(
                        CatalogProposalRow.tenant_id == scope.tenant_id,
                        CatalogProposalRow.customer_id == scope.customer_id,
                        CatalogProposalRow.actor_subject == scope.actor_subject,
                    )
                    .order_by(CatalogProposalRow.created_at.desc(), CatalogProposalRow.id.desc())
                    .limit(20)
                    .with_for_update()
                )
            ).all()
            now = await self._clock(session)
            for row in rows:
                if row.status == "pending" and row.expires_at <= now:
                    row.status, row.finished_at = "expired", now
            return tuple(_proposal(row) for row in rows)

    @_safe_storage_errors
    async def reject(self, scope: CatalogScope, proposal_id: UUID) -> CatalogProposal:
        async with self._catalog._transaction() as session:
            row = await self._owned(session, scope, proposal_id)
            if row.status == "pending":
                row.status, row.finished_at = "rejected", await self._clock(session)
            return _proposal(row)

    @_safe_storage_errors
    async def confirm(self, scope: CatalogScope, proposal_id: UUID, digest: str) -> CatalogProposal:
        async with self._catalog._transaction() as session:
            row = await self._owned(session, scope, proposal_id)
            if (
                not isinstance(digest, str)
                or not digest.isascii()
                or not hmac.compare_digest(row.digest, digest)
            ):
                raise ProposalError("PROPOSAL_CONTENT_MISMATCH")
            if row.status != "pending":
                return _proposal(row)
            input = CatalogProposalInput.model_validate(row.input_snapshot)
            try:
                async with session.begin_nested():
                    result = await self._catalog.execute_in_transaction(
                        session, scope, input.command(row.execution_request_id, row.trace_id)
                    )
            except CatalogManagementError as error:
                if error.code not in {
                    "PRODUCT_VERSION_CONFLICT",
                    "PRODUCT_NOT_FOUND",
                    "PRODUCT_STATE_CONFLICT",
                }:
                    raise
                row.status, row.finished_at = "stale", await self._clock(session)
            else:
                row.status, row.finished_at = "applied", await self._clock(session)
                row.result_snapshot = _snapshot(result.product)
            await session.flush()
            return _proposal(row)
