"""Approval and durable job admission share a short transaction without provider I/O."""

import hashlib
import hmac
import json
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.image_assets import _safe
from ecommerce_agent.infrastructure.database.image_jobs import PostgresImageJobRepository
from ecommerce_agent.infrastructure.database.models import ImageProposalRow
from ecommerce_agent.media.assets import AssetError, AssetScope, require_digest
from ecommerce_agent.media.image_proposals import ImageProposal, ImageReference
from ecommerce_agent.media.jobs import ImageJobInput


def _view(row: ImageProposalRow) -> ImageProposal:
    return ImageProposal.model_validate(
        {
            "proposal_id": row.id,
            "client_request_id": row.client_request_id,
            "digest": row.digest,
            "model": row.model,
            "input": row.input_snapshot,
            "references": row.reference_snapshot,
            "status": row.status,
            "created_at": row.created_at,
            "expires_at": row.expires_at,
            "finished_at": row.finished_at,
            "job_id": row.job_id,
        }
    )


class PostgresImageProposalRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._jobs = PostgresImageJobRepository(factory)
        self._assets = self._jobs._assets

    async def _references(
        self,
        session: AsyncSession,
        scope: AssetScope,
        input: ImageJobInput,
    ) -> list[dict[str, object]]:
        tickets = await self._jobs._inputs(session, scope, input)
        return [
            ImageReference.model_validate(ticket.asset).model_dump(mode="json")
            for ticket in tickets
        ]

    async def _owned(
        self,
        session: AsyncSession,
        scope: AssetScope,
        proposal_id: UUID,
    ) -> ImageProposalRow:
        await self._assets._authorize(session, scope)
        row = await session.get(
            ImageProposalRow, (scope.tenant_id, proposal_id), with_for_update=True
        )
        if (
            row is None
            or row.customer_id != scope.customer_id
            or row.actor_subject != scope.subject
        ):
            raise AssetError("ASSET_NOT_FOUND")
        now = await self._jobs._clock(session)
        if row.status == "pending" and row.expires_at <= now:
            row.status, row.finished_at = "expired", now
        return row

    @_safe
    async def propose(
        self,
        scope: AssetScope,
        request_id: UUID,
        trace_id: UUID,
        input: ImageJobInput,
        model: str,
        *,
        source_run_id: UUID | None = None,
    ) -> ImageProposal:
        if (
            (source_run_id is not None and not isinstance(source_run_id, UUID))
            or not isinstance(request_id, UUID)
            or not isinstance(trace_id, UUID)
            or not isinstance(model, str)
            or not 1 <= len(model) <= 256
            or any(not 0x21 <= ord(char) <= 0x7E for char in model)
        ):
            raise AssetError("INVALID_IMAGE")
        input = ImageJobInput.model_validate(input.model_dump())
        fingerprint = hashlib.sha256(input.model_dump_json().encode()).hexdigest()
        async with self._assets._transaction() as session:
            await self._assets._authorize(session, scope)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"image-proposals:{scope.tenant_id}"},
            )
            old = await session.scalar(
                select(ImageProposalRow)
                .where(
                    ImageProposalRow.tenant_id == scope.tenant_id,
                    ImageProposalRow.customer_id == scope.customer_id,
                    ImageProposalRow.actor_subject == scope.subject,
                    ImageProposalRow.client_request_id == request_id,
                )
                .with_for_update()
            )
            now = await self._jobs._clock(session)
            if old is not None:
                if old.request_fingerprint != fingerprint or old.source_run_id != source_run_id:
                    raise AssetError("ASSET_CONFLICT")
                if old.status == "pending" and old.expires_at <= now:
                    old.status, old.finished_at = "expired", now
                return _view(old)
            total, active = (
                await session.execute(
                    select(
                        func.count(),
                        func.count().filter(
                            ImageProposalRow.status == "pending",
                            ImageProposalRow.expires_at > now,
                        ),
                    ).where(ImageProposalRow.tenant_id == scope.tenant_id)
                )
            ).one()
            if total >= 10000 or active >= 20:
                raise AssetError("ASSET_CAPACITY_EXCEEDED")
            references = await self._references(session, scope, input)
            proposal_id, expires = uuid4(), now + timedelta(minutes=15)
            snapshot = input.model_dump(mode="json")
            digest = hashlib.sha256(
                json.dumps(
                    {
                        "version": 1,
                        "id": str(proposal_id),
                        "model": model,
                        "input": snapshot,
                        "references": references,
                        "expires_at": expires.isoformat(),
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            row = ImageProposalRow(
                tenant_id=scope.tenant_id,
                id=proposal_id,
                customer_id=scope.customer_id,
                actor_subject=scope.subject,
                client_request_id=request_id,
                execution_request_id=uuid4(),
                trace_id=trace_id,
                source_run_id=source_run_id,
                request_fingerprint=fingerprint,
                digest=digest,
                model=model,
                input_snapshot=snapshot,
                reference_snapshot=references,
                status="pending",
                created_at=now,
                expires_at=expires,
            )
            session.add(row)
            await session.flush()
            return _view(row)

    @_safe
    async def get(self, scope: AssetScope, proposal_id: UUID) -> ImageProposal:
        async with self._assets._transaction() as session:
            return _view(await self._owned(session, scope, proposal_id))

    @_safe
    async def list(self, scope: AssetScope) -> tuple[ImageProposal, ...]:
        async with self._assets._transaction() as session:
            await self._assets._authorize(session, scope)
            rows = (
                await session.scalars(
                    select(ImageProposalRow)
                    .where(
                        ImageProposalRow.tenant_id == scope.tenant_id,
                        ImageProposalRow.customer_id == scope.customer_id,
                        ImageProposalRow.actor_subject == scope.subject,
                    )
                    .order_by(ImageProposalRow.created_at.desc(), ImageProposalRow.id.desc())
                    .limit(20)
                    .with_for_update()
                )
            ).all()
            now = await self._jobs._clock(session)
            for row in rows:
                if row.status == "pending" and row.expires_at <= now:
                    row.status, row.finished_at = "expired", now
            return tuple(_view(row) for row in rows)

    @_safe
    async def reject(self, scope: AssetScope, proposal_id: UUID) -> ImageProposal:
        async with self._assets._transaction() as session:
            row = await self._owned(session, scope, proposal_id)
            if row.status == "pending":
                row.status, row.finished_at = "rejected", await self._jobs._clock(session)
            return _view(row)

    @_safe
    async def confirm(
        self,
        scope: AssetScope,
        proposal_id: UUID,
        digest: str,
        model: str,
    ) -> ImageProposal:
        require_digest(digest)
        async with self._assets._transaction() as session:
            row = await self._owned(session, scope, proposal_id)
            if not hmac.compare_digest(row.digest, digest):
                raise AssetError("ASSET_CONFLICT")
            if row.status != "pending":
                return _view(row)
            # Match upload reservation/admission: tenant lock before asset row locks.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"image-assets:{scope.tenant_id}"},
            )
            input = ImageJobInput.model_validate(row.input_snapshot)
            stale = row.model != model
            if not stale:
                try:
                    stale = await self._references(session, scope, input) != row.reference_snapshot
                except AssetError as error:
                    if error.code != "INVALID_IMAGE":
                        raise
                    stale = True
            now = await self._jobs._clock(session)
            # Lock contention must not extend the user's approval window.
            if row.expires_at <= now:
                row.status, row.finished_at = "expired", now
            elif stale:
                row.status, row.finished_at = "stale", now
            else:
                job = await self._jobs.submit_in_transaction(
                    session,
                    scope,
                    row.execution_request_id,
                    row.trace_id,
                    input,
                    row.model,
                )
                row.status, row.job_id = "accepted", job.job_id
                row.finished_at = await self._jobs._clock(session)
            await session.flush()
            return _view(row)
